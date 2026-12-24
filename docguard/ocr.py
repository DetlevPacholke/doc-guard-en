"""Local text recognition with the OCR built into Windows.

Public interface: available(), read(), agreement(), read_faint(), compare().
For another operating system only _recognize() has to be replaced.
"""
from __future__ import annotations

import asyncio
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache

import numpy as np
from PIL import Image, ImageFilter

from . import limits as L


@dataclass
class Word:
    text: str
    box: tuple  # pixels in the image passed in: x0, y0, x1, y1
    line: int


@lru_cache(1)
def _engine():
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
        # German also reads English. The other way round, umlauts are missing.
        for tag in ("de-DE", "en-US", "en-GB"):
            if OcrEngine.is_language_supported(Language(tag)):
                return OcrEngine.try_create_from_language(Language(tag))
        return OcrEngine.try_create_from_user_profile_languages()
    except (ImportError, OSError):
        return None


def available() -> bool:
    return _engine() is not None


def _recognize(im: Image.Image) -> list[Word]:
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    f = 1.0
    limit = OcrEngine.max_image_dimension
    if max(im.size) > limit:
        f = limit / max(im.size)
        im = im.resize((max(1, int(im.width * f)), max(1, int(im.height * f))))
    if min(im.size) < 50:  # otherwise the engine does not read very flat images
        im2 = Image.new("RGB", (max(im.width, 50), max(im.height, 50)), im.convert("RGB").getpixel((0, 0)))
        im2.paste(im)
        im = im2

    async def go():
        w = DataWriter()
        w.write_bytes(im.convert("RGBA").tobytes())
        bmp = SoftwareBitmap.create_copy_from_buffer(w.detach_buffer(), BitmapPixelFormat.RGBA8, im.width, im.height)
        return await _engine().recognize_async(bmp)

    res = asyncio.run(go())
    a = math.radians(res.text_angle or 0)
    cx, cy = im.width / 2, im.height / 2
    out = []
    for n, line in enumerate(res.lines):
        for w in line.words:
            b = w.bounding_rect
            # For skewed scans the boxes refer to the straightened image.
            x, y = b.x + b.width / 2 - cx, b.y + b.height / 2 - cy
            x, y = x * math.cos(a) - y * math.sin(a) + cx, x * math.sin(a) + y * math.cos(a) + cy
            out.append(Word(w.text, ((x - b.width / 2) / f, (y - b.height / 2) / f,
                                     (x + b.width / 2) / f, (y + b.height / 2) / f), n))
    return out


_WORD = re.compile(r"[^\W\d_]*[^\W\d_]{2}(?:[-/.'’][^\W\d_]+)*")
_NUM = re.compile(r"[\d.,:/%€$§()+-]*\d[\d.,:/%€$§()+-]*")


def _plausible(token: str) -> bool:
    t = token.strip(".,;:!?()[]„“”\"'‚‘’»«")
    if _NUM.fullmatch(t):
        return True
    if not _WORD.fullmatch(t) or not (t.isupper() or t[1:].islower() or re.search(r"[-/.'’]", t)):
        return False
    return len(t) <= 3 or bool(re.search(r"[aeiouyäöü]", t, re.I))


def _score(words) -> int:
    return sum(len(w.text) for w in words if len(w.text) > 1 and _plausible(w.text))


def quality(words) -> float:
    """Share of characters in words that look like language (0..1)."""
    total = sum(len(w.text) for w in words)
    return _score(words) / total if total else 0.0


def text(words) -> str:
    out, last = [], None
    for w in words:
        out.append(("" if last is None else " " if w.line == last else "\n") + w.text)
        last = w.line
    return "".join(out)


def read(im: Image.Image, retry: bool = True) -> list[Word]:
    """Reads the image. If the result is poor, also denoised and rotated."""
    best = _recognize(im)
    if not retry or quality(best) >= L.OCR_GOOD and _score(best) >= 20:
        return best
    if np.asarray(im.convert("L").resize((200, 200), Image.BOX)).std() < 0.5:
        return best  # blank page
    if len(best) < 3:
        # Sometimes only the page segmentation fails. A different size then helps.
        for f in (0.7, 1.25):
            size = (max(1, int(im.width * f)), max(1, int(im.height * f)))
            other = _recognize(im.resize(size, Image.BICUBIC))
            if _score(other) * quality(other) > _score(best) * quality(best) + 2:
                best = [Word(w.text, tuple(v / f for v in w.box), w.line) for w in other]
        if quality(best) >= L.OCR_GOOD and _score(best) >= 20:
            return best
        if not best and im.width * im.height > 4_000_000:  # large photos without text: try rotations on a smaller copy
            f = (4_000_000 / (im.width * im.height)) ** 0.5
            return [Word(w.text, tuple(v / f for v in w.box), w.line)
                    for w in read(im.resize((int(im.width * f), int(im.height * f)), Image.BICUBIC))]
    tries = [(_recognize(im.filter(ImageFilter.MedianFilter(3))), None)]
    for op in (Image.ROTATE_90, Image.ROTATE_180, Image.ROTATE_270):
        tries.append((_recognize(im.transpose(op)), op))
    top = _score(best) * quality(best)
    for words, op in tries:
        s = _score(words) * quality(words)
        if s > top * 1.15 + 2:
            top, best = s, [Word(w.text, _back(w.box, op, *im.size), w.line) for w in words]
    return best


def _back(b, op, w, h):
    x0, y0, x1, y1 = b
    if op == Image.ROTATE_90:
        return w - y1, x0, w - y0, x1
    if op == Image.ROTATE_180:
        return w - x1, h - y1, w - x0, h - y0
    if op == Image.ROTATE_270:
        return y0, h - x1, y1, h - x0
    return b


def agreement(im: Image.Image, words) -> tuple[float, list[Word]]:
    """Second reading at a different scale. The OCR reads uncertain passages
    differently, so the agreement (0..1) stands in for the missing confidence value."""
    second = read(im.resize((int(im.width * 1.25), int(im.height * 1.25)), Image.BICUBIC))
    # Compare regardless of order: the OCR reads columns and tables in varying order.
    a, b = (Counter(k for w in ws if (k := key(w.text))) for ws in (words, second))
    total = sum(a.values()) + sum(b.values())
    return 2 * sum((a & b).values()) / total if total else 0.0, second


def read_faint(im: Image.Image, seen=()) -> tuple[list[Word], list[Word]]:
    """Faint text that read() misses: (below the visibility limit, faintly visible)."""
    rgb = np.asarray(im.convert("RGB")).astype(np.int16)
    back, strong = _background(rgb)
    d = np.abs(rgb - back).max(2)
    if np.median(d) >= 1:  # smooth noisy images only, otherwise fine print suffers
        d = np.abs(np.asarray(im.convert("RGB").filter(ImageFilter.BoxBlur(1))).astype(np.int16) - back).max(2)
    d[strong] = 0
    noise = 3 * float(np.median(d))
    weak = (d > noise + 1) & (d < 45) & ~strong
    if noise > 30 or weak.mean() < 0.0003:
        return [], []
    gain = 170 / max(3.0, float(np.percentile(d[weak], 90)) - noise)
    boosted = Image.fromarray((255 - np.clip((d - noise) * gain, 0, 255)).astype(np.uint8))
    lines = {}
    for w in _recognize(boosted):
        if any(_overlap(w.box, s.box) for s in seen):
            continue
        lines.setdefault(w.line, []).append(w)
    hidden, pale = [], []
    for ws in lines.values():
        # Image noise produces gibberish, real lines consist of words.
        if quality(ws) < 0.7 or _score(ws) < 6:
            continue
        contrast = []
        for w in ws:
            x0, y0, x1, y1 = (max(0, int(v)) for v in w.box)
            area = rgb[y0:y1 + 1, x0:x1 + 1].reshape(-1, 3)
            contrast.append(int((np.percentile(area, 98, 0) - np.percentile(area, 2, 0)).max()) if area.size else 0)
        (hidden if np.median(contrast) < L.MIN_CONTRAST else pale).extend(ws)
    return hidden, pale


def _background(rgb):
    """Background without strong image parts, otherwise their edges outshine faint text."""
    h, w = rgb.shape[:2]
    n = 32
    pad = np.pad(rgb, ((0, -h % n), (0, -w % n), (0, 0)), mode="edge")
    blocks = pad.reshape(pad.shape[0] // n, n, pad.shape[1] // n, n, 3).swapaxes(1, 2).reshape(-1, n * n, 3)
    med = np.median(blocks[:, ::7], 1).reshape(pad.shape[0] // n, pad.shape[1] // n, 3).astype(np.uint8)
    rough = np.asarray(Image.fromarray(med).resize((pad.shape[1], pad.shape[0]), Image.BILINEAR))[:h, :w]
    strong = np.abs(rgb - rough.astype(np.int16)).max(2) >= 45
    strong = np.asarray(Image.fromarray(strong.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(5))) > 0
    filled = np.where(strong[..., None], rough, rgb).astype(np.uint8)
    return np.asarray(Image.fromarray(filled).filter(ImageFilter.GaussianBlur(12))).astype(np.int16), strong


def _overlap(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and a[1] < (b[1] + b[3]) / 2 < a[3]


# ---- Compare text layer with image ----
_SAME = str.maketrans({"i": "l", "1": "l", "|": "l", "j": "l", "0": "o", "5": "s", "8": "b", "ı": "l"})


def key(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.replace("ß", "ss")).casefold().translate(_SAME)
    return "".join(c for c in s if c.isalnum())


MATCH, DIFFERS, UNREAD, SHORT = "same", "different", "unread", "short"


def compare(words: list[dict], seen: list[Word]) -> None:
    """Sets the field 'state' for every word of the text layer {'text','box'}."""
    grid = {}
    for n, s in enumerate(seen):
        for gy in range(int(s.box[1] // 40), int(s.box[3] // 40) + 1):
            grid.setdefault(gy, []).append(n)
    for w in words:
        want = key(w["text"])
        if len(want) < 3:
            w["state"] = SHORT
            continue
        x0, y0, x1, y1 = w["box"]
        pad = (y1 - y0) * 0.35
        near = {n for gy in range(int((y0 - pad) // 40), int((y1 + pad) // 40) + 1) for n in grid.get(gy, ())}
        cand = []
        for n in sorted(near):
            a, b, c, d = seen[n].box
            if y0 - pad < (b + d) / 2 < y1 + pad and min(x1, c) - max(x0, a) > 0.2 * min(x1 - x0, c - a):
                cand.append((a, seen[n].text))
        got = key("".join(t for _, t in sorted(cand)))
        if len(got) < 2:
            w["state"] = UNREAD
            continue
        same = sum(m.size for m in SequenceMatcher(None, want, got, autojunk=False).get_matching_blocks())
        w["state"] = MATCH if same >= 0.55 * min(len(want), max(len(got), 3)) else DIFFERS


def runs(words: list[dict], state: str) -> list[dict]:
    """Words from consecutive runs; single OCR misreadings do not count."""
    out, cur = [], []
    for w in words + [{"state": MATCH, "text": ""}]:
        if w["state"] == state:
            cur.append(w)
        elif w["state"] != SHORT:
            if len(cur) >= 3 and sum(len(key(x["text"])) for x in cur) >= L.HIDDEN_MIN_CHARS:
                out += cur
            cur = []
    return out
