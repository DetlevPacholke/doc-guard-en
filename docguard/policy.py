"""Decision matrix: fixed, explainable rules instead of a score."""
from __future__ import annotations

from . import content
from .limits import HIDDEN_MIN_CHARS
from .model import HIDDEN, INFO, ORIGIN, SIDE, UNICODE, UNVERIFIED, VISIBLE_AI, ScanResult

QUARANTINE, NOT_SCANNABLE, NOTICE, CLEAR = "quarantine", "not_scannable", "note", "cleared"
LABEL = {QUARANTINE: "Quarantine", NOT_SCANNABLE: "Not scannable",
         NOTICE: "Cleared with note", CLEAR: "Cleared"}


def decide(r: ScanResult) -> dict:
    # The amount counts per document, so splitting text into small pieces does not help.
    hidden = [f for f in r.findings if f.kind == HIDDEN]
    enough = sum(f.chars for f in hidden) >= HIDDEN_MIN_CHARS
    hidden_signals = content.signals(" ".join(f.text for f in hidden))
    for f in r.findings:
        f.signals = content.signals(f.text) + content.markers(f.text) if f.text and f.kind != ORIGIN else []
        if f.kind == HIDDEN:
            f.severity = ("high" if f.signals or (hidden_signals and f.chars >= HIDDEN_MIN_CHARS)
                          else "medium" if enough else "note")
        elif f.kind == UNICODE:
            f.severity = "high" if f.signals else "medium" if f.chars >= HIDDEN_MIN_CHARS else "note"
        elif f.kind == VISIBLE_AI:
            f.severity = "medium"
        elif f.kind == SIDE:
            f.severity = "high" if content.signals(f.text) else "note"
        elif f.kind == UNVERIFIED:
            f.severity = "unchecked"
        elif f.kind in (INFO, ORIGIN):
            f.severity = "info"
    sev = {f.severity for f in r.findings}
    order = {"high": 0, "medium": 1, "unchecked": 2, "note": 3, "info": 4}
    r.findings.sort(key=lambda f: (order[f.severity], f.page or 0))
    if sev & {"high", "medium"}:
        status, level = QUARANTINE, "high" if "high" in sev else "medium"
    elif r.errors or "unchecked" in sev:
        status, level = NOT_SCANNABLE, ""
    elif "note" in sev:
        status, level = NOTICE, ""
    else:
        status, level = CLEAR, ""
    return {"status": status, "level": level,
            "label": LABEL[status] + (f" ({level})" if level else "")}
