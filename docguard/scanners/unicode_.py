"""Finds and decodes invisible Unicode characters."""
from __future__ import annotations

import re
import unicodedata

from ..model import UNICODE, Finding

ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff\u180e\u2061\u2062\u2063\u2064\u034f"
BIDI_OVERRIDE = "\u202d\u202e"
# Regional flags (England, Scotland, Wales) use tag characters legitimately.
FLAG = re.compile("\U0001F3F4[\U000E0020-\U000E007E]{1,8}\U000E007F")
TAGS = re.compile("[\U000E0000-\U000E007F]+")
VS = re.compile("[\ufe00-\ufe0f\U000E0100-\U000E01EF]{4,}")
_STRIP = re.compile("[" + ZERO_WIDTH + "\u00ad\u200e\u200f\u202a-\u202e\u2066-\u2069"
                    "\ufe00-\ufe0f\U000E0000-\U000E007F\U000E0100-\U000E01EF]")


def normalize(text: str) -> str:
    """Text without invisible characters, the basis for the content rules."""
    return unicodedata.normalize("NFKC", _STRIP.sub("", text))


def decode_tags(s: str) -> str:
    return "".join(chr(ord(c) - 0xE0000) for c in s if 0xE0020 <= ord(c) <= 0xE007E)


def decode_vs(s: str) -> str:
    data = bytes(ord(c) - 0xFE00 if ord(c) <= 0xFE0F else ord(c) - 0xE0100 + 16 for c in s)
    text = data.decode("utf-8", "replace")
    return text if sum(c.isprintable() for c in text) >= 0.8 * len(text) else ""


def scan(text: str, where: str, page: int | None = None) -> list[Finding]:
    out: list[Finding] = []
    rest = FLAG.sub("", text)
    tags = "".join(TAGS.findall(rest))
    if tags:
        out.append(Finding(UNICODE, "Invisible Unicode tag characters", where,
                           decode_tags(tags), len(tags), page))
    for m in VS.finditer(rest):
        out.append(Finding(UNICODE, "Chain of variation selectors", where,
                           decode_vs(m.group()), len(m.group()), page))
    # Joiners in emoji are normal and do not count.
    zw = sum(1 for i, c in enumerate(rest) if c in ZERO_WIDTH and not (
        c == "\u200d" and i and ord(rest[i - 1]) > 0x2000))
    if zw >= 8:
        out.append(Finding(UNICODE, "Cluster of zero-width characters", where,
                           f"{zw} characters without visible width", zw, page))
    n = sum(rest.count(c) for c in BIDI_OVERRIDE)
    if n:
        out.append(Finding(UNICODE, "Forced reversal of the writing direction", where,
                           f"{n} control characters", n, page))
    return out
