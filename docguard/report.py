"""Scan report as a self-contained HTML file. All document contents are escaped."""
from __future__ import annotations

import base64
import unicodedata
from html import escape
from pathlib import Path

SEV = {"high": "High", "medium": "Medium", "unchecked": "Not scanned", "note": "Note", "info": "Info"}
KIND = {"hidden_text": "Hidden text", "invisible_characters": "Invisible characters",
        "visible_ai_instruction": "Visible instruction to an AI", "side_content": "Content beside the text",
        "unverifiable": "Not verifiable", "info": "Info"}
ADVICE = {
    "quarantine": "Do not pass this document to an AI. A person should check the findings. "
                   "A finding is a suspicion and proves neither intent nor author.",
    "not_scannable": "The document could not be scanned completely. Assess it manually or request a new file.",
    "note": "No suspicious amount of text found. Please look at the notes briefly.",
    "cleared": "The checks listed below found nothing suspicious.",
}
CSS = """
:root{--ink:#17212e;--mut:#5a6675;--line:#d9dfe7;--bg:#f5f7fa}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 "Segoe UI",system-ui,sans-serif}
main{max-width:920px;margin:0 auto;padding:32px 20px 64px}h1{font-size:24px;margin:0 0 4px;overflow-wrap:anywhere}
h2{font-size:18px;margin:32px 0 12px}.mut{color:var(--mut);font-size:14px}
.box{background:#fff;border:1px solid var(--line);border-radius:8px;padding:16px 18px;margin:12px 0}
.status{border-left:6px solid}.quarantine{border-left-color:#b3261e}.not_scannable{border-left-color:#6b7280}
.note{border-left-color:#b7791f}.cleared{border-left-color:#2e7d4f}.status strong{font-size:20px}
.tag{display:inline-block;font-size:13px;font-weight:600;padding:1px 8px;border-radius:4px;background:#e8ecf1;margin-right:8px}
.t-high{background:#f9dedc;color:#8c1d18}.t-medium{background:#fdebc8;color:#7a4b00}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:10px 12px;
font:14px/1.5 Consolas,monospace;margin:10px 0 0;max-height:320px;overflow:auto}
img{max-width:100%;border:1px solid var(--line);background:#fff}table{border-collapse:collapse;width:100%;font-size:14px}
td{padding:5px 8px 5px 0;border-top:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}td:first-child{color:var(--mut);width:180px}
ul{margin:6px 0;padding-left:20px}@media print{body{background:#fff}.box{break-inside:avoid}pre{max-height:none}}
"""


def show(text: str) -> str:
    """Makes control and invisible characters visible, then escapes the text."""
    out = []
    for c in text:
        if c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs"):
            out.append(f"\u27e8U+{ord(c):04X}\u27e9")
        else:
            out.append(c)
    return escape("".join(out))


def html(rep: dict, image_dir: Path | None) -> str:
    p = ['<!doctype html><html lang="en"><head><meta charset="utf-8">'
         "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'\">"
         '<meta name="viewport" content="width=device-width,initial-scale=1">'
         f"<title>Scan report {show(rep['file'])}</title><style>{CSS}</style></head><body><main>",
         f"<h1>Scan report: {show(rep['file'])}</h1><p class=mut>Scanned on {escape(rep['scanned_at'])}</p>",
         f"<div class='box status {rep['status']}'><strong>{escape(rep['label'])}</strong><br>{ADVICE[rep['status']]}</div>"]
    if rep["errors"]:
        p.append("<div class=box><b>Problems during the scan</b><ul>" +
                 "".join(f"<li>{show(e)}</li>" for e in rep["errors"]) + "</ul></div>")
    origin = [f for f in rep["findings"] if f["kind"] == "origin"]
    findings = [f for f in rep["findings"] if f["kind"] != "origin"]
    p.append(f"<h2>Findings ({sum(f['severity'] != 'info' for f in findings)})</h2>")
    if not findings:
        p.append("<p>No findings.</p>")
    for f in findings:
        p.append(f"<div class=box><span class='tag t-{f['severity']}'>{SEV[f['severity']]}</span><b>{show(f['technique'])}</b>"
                 f"<div class=mut>{KIND[f['kind']]} · {show(f['where'])}" + (f" · {f['chars']} characters" if f["chars"] else "") + "</div>")
        if f["signals"]:
            p.append(f"<div>Content: {escape(', '.join(f['signals']))}</div>")
        if f["text"]:
            t = f["text"]
            p.append(f"<pre>{show(t[:3000])}{' …' if len(t) > 3000 else ''}</pre>")
        p.append("</div>")
    if image_dir and rep["page_images"]:
        p.append("<h2>Findings in the page image</h2><p class=mut>Outlined in red: text here cannot be seen, can barely be seen, or is stored differently from how it looks.</p>")
        for page, name in rep["page_images"].items():
            fp = image_dir / Path(name).name
            if fp.is_file():
                p.append(f"<div class=box><b>{'Image' if origin else 'Page'} {int(page)}</b><br><img alt='Page {int(page)}' src='data:image/png;base64,"
                         f"{base64.b64encode(fp.read_bytes()).decode()}'></div>")
    if origin:
        p.append("<h2>Origin and editing</h2><p class=mut>These details are for information only and have no effect on the result.</p>"
                 "<div class=box><table>" + "".join(f"<tr><td>{show(f['technique'])}</td><td>{show(f['text'])}</td></tr>" for f in origin) + "</table></div>")
    p.append("<h2>Scope of the scan</h2><div class=box><b>Not scanned</b><ul>" +
             "".join(f"<li>{escape(x)}</li>" for x in rep["not_covered"]) + "</ul></div>")
    rows = [("File size", f"{rep['size'] / 1024:.0f} KB"), ("Pages", rep["pages"] or "not determined"),
            ("SHA-256", rep["sha256"]), ("Scan duration", f"{rep['duration_s']} s"),
            ("Version", f"doc-guard {rep['version']}, rules {rep['rules_version']}")]
    p.append("<h2>Record</h2><div class=box><table>" +
             "".join(f"<tr><td>{a}</td><td>{escape(str(b))}</td></tr>" for a, b in rows) + "</table></div>")
    p.append("<p class=mut>This report contains the hidden text in plain text. It is meant for people and must not "
             "be passed to an AI system.</p></main></body></html>")
    return "".join(p)
