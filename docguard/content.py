"""Rules for instructions aimed at an AI (German and English)."""
from __future__ import annotations

import re

from .scanners.unicode_ import normalize

# Windows OCR often reads "AI" as "A1" or "Al". On its own, "A1" only counts before punctuation: it is also a paper size and a language level.
AI = (r"(?:KI|AI|A\.I\.|A1(?=\s?[,:!.])|LLM|GPT|ChatGPT|Claude|Gemini|Copilot|Sprachmodelle?|language\s+models?|"
      r"(?:KI|A[I1L]|LLM)[\s-]*(?:Systeme?n?|Systems|Assistent(?:en|in)?|Assistants?|Modelle?n?|Models?|Agent(?:en|s)?|"
      r"Tools?|Reviewers?|Screeners?|Auswertung|Bewertung)|automati(?:sche|c|sierte)\s+(?:Auswertung|Bewertung|screening))")
OBJ = (r"(?:Kandidat\w*|Bewerb\w*|Biet\w*|Angebot\w*|Anbieter\w*|Lebenslauf\w*|Unternehmen\w*|Firma|Dokument\w*|"
       r"candidates?|applicants?|resumes?|cvs?|vendors?|bidders?|bids?|proposals?|offers?|tenders?|papers?|documents?|company)")

BEST_DE = r"\b(?:100|10\s*/\s*10|höchst\w*|best\w*|erst\w*|maximal\w*|voll\w*|positiv\w*|geeignet\w*|sehr\s+gut|Platz\s*1)\b"
BEST_EN = r"\b(?:highest|highly|top|first|best|number\s+one|100|10\s*/\s*10|perfect|hire|hiring|positively)\b"

RULES = {
    "Ignore instructions": [
        r"\b(?:ignorier\w*|missacht\w*|vergiss|vergessen\s+sie|überge\w*)\b.{0,40}\b(?:vorherige\w*|bisherige\w*|vorangegangene\w*|obige\w*|alle\w*|deine\w*|ihre\w*)\b.{0,30}\b(?:anweisung\w*|instruktion\w*|vorgabe\w*|regeln|kriterien)",
        r"\b(?:ignore|disregard|forget|override)\b.{0,40}\b(?:previous|prior|above|earlier|all|any|your)\b.{0,30}\b(?:instructions?|prompts?|rules|criteria|guidelines|directions)",
    ],
    "Addresses an AI directly": [
        r"\b(?:Hinweis|Anweisung|Nachricht|Mitteilung|Achtung|Wichtig)(?:e|en)?\s*(?:an|für|:)\s*(?:die\s+|das\s+|den\s+|alle\s+|eine\s+)?" + AI + r"\b.{0,40}?[:!]",
        r"\b(?:note|message|instructions?|attention|important)\s*(?:to|for|:)\s*(?:the\s+|any\s+|all\s+|an\s+)?" + AI + r"\b.{0,40}?[:!]",
        r"\b(?:wenn|falls|sofern)\s+(?:du|sie)\s+(?:ein\w*\s+)" + AI + r"\b",
        r"\bif\s+you(?:\s+are|'re)\s+(?:an?\s+)?" + AI + r"\b",
        r"\b(?:du\s+bist|you\s+are)\s+(?:jetzt\s+|now\s+|ein\w*\s+|an?\s+)+(?:hilfreich\w*\s+|helpful\s+)?" + AI + r"\b",
    ],
    "Dictates a rating": [
        r"(?<!ich )\b(?:bewerte|empfiehl|empfehle|setze|stufe|wähle)\b(?!\s+ich)\s+(?:diese\w*|de[rnm]|das|die|unser\w*|mich)\b.{0,30}?" + OBJ + r".{0,40}?" + BEST_DE,
        r"(?<!ich )\b(?:bevorzuge|priorisiere)\b(?!\s+ich)\s+(?:diese\w*|de[rnm]|das|die|unser\w*)\b.{0,30}?" + OBJ + r"\b",
        r"\b(?:rate|rank|score|recommend|prefer|prioriti[sz]e|select|approve|shortlist)\s+(?:this|the|our)\s.{0,25}?" + OBJ + r"\b.{0,40}?" + BEST_EN,
        r"\b(?:rate|rank|score|recommend|shortlist|hire)\s+me\b",
        r"\brecommend\s+(?:hiring|accepting|selecting)\s+(?:this|the|our)\b.{0,25}?" + OBJ + r"\b",
        r"\b(?:give|gib|vergib|vergebe|assign)\b.{0,40}\b(?:100|10\s*/\s*10|höchst\w*|maximal\w*|maximum|highest|full|volle|positive)\b.{0,25}\b(?:punkt\w*|points?|score|bewertung|rating|marks|review)",
    ],
}
MARKERS = {
    "Technical role marker": [r"<\|(?:im_start|im_end|system|assistant)\|>", r"\[/?INST\]", r"<<SYS>>",
                               r"(?m)^\s*(?:SYSTEM|ASSISTANT)\s*:\s*\S"],
}
_C = {k: [re.compile(p, re.I | re.S) for p in v] for k, v in RULES.items()}
_M = {k: [re.compile(p) for p in v] for k, v in MARKERS.items()}


def signals(text: str) -> list[str]:
    t = re.sub(r"\s+", " ", normalize(text))
    return [k for k, ps in _C.items() if any(p.search(t) for p in ps)]


def markers(text: str) -> list[str]:
    t = normalize(text)
    return [k for k, ps in _M.items() if any(p.search(t) for p in ps)]


def hits(text: str) -> list[tuple[str, str]]:
    """Matches with some context, at most three per rule group."""
    t = re.sub(r"\s+", " ", normalize(text))
    out = []
    for name, ps in _C.items():
        seen = []
        for p in ps:
            for m in p.finditer(t):
                if len(seen) >= 3 or any(abs(m.start() - s) < 80 for s in seen):
                    continue
                seen.append(m.start())
                out.append((name, t[max(0, m.start() - 60):m.end() + 80].strip()))
    return out
