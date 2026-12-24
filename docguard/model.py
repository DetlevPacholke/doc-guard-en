"""Common format for findings."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

# Kinds of findings. What they mean for the result is defined in policy.py.
HIDDEN = "hidden_text"        # invisible to people, readable by machines
UNICODE = "invisible_characters"
VISIBLE_AI = "visible_ai_instruction"
SIDE = "side_content"               # metadata, comments, deleted text and so on
UNVERIFIED = "unverifiable" # content is present but cannot be scanned here
INFO = "info"
ORIGIN = "origin"                # details about the origin, no effect on the result


@dataclass
class Finding:
    kind: str
    technique: str                  # readable name
    where: str
    text: str = ""
    chars: int = 0                  # number of letters and digits affected
    page: int | None = None
    boxes: list = field(default_factory=list)  # fractions of the page: x0, y0, x1, y1
    signals: list = field(default_factory=list)
    severity: str = ""


@dataclass
class ScanResult:
    findings: list[Finding] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    visible_text: str = ""
    pages: int | None = None
    page_images: dict = field(default_factory=dict)  # page -> file name
    not_covered: list[str] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


class NotScannable(Exception):
    """File cannot be scanned completely. Never leads to a release."""


def alnum(text: str) -> int:
    return sum(c.isalnum() for c in text)
