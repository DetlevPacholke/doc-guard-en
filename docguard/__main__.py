"""Command line: python -m docguard web | scan <file or folder> ... | gateway | mcp | selftest"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import EXTENSIONS
from .engine import scan_file


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="docguard", description="Finds hidden AI instructions in PDF, DOCX and image files.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="scan files or folders")
    s.add_argument("paths", nargs="+", type=Path)
    s.add_argument("--out", type=Path, default=Path("reports"), help="folder for reports (default: reports)")
    w = sub.add_parser("web", help="start the web interface on this computer")
    w.add_argument("--port", type=int, default=8783)
    w.add_argument("--no-browser", action="store_true")
    g = sub.add_parser("gateway", help="start the gateway with review interface and REST access")
    g.add_argument("--port", type=int, default=8782)
    g.add_argument("--no-browser", action="store_true")
    sub.add_parser("mcp", help="MCP server for AI programs (started by the AI program)")
    sub.add_parser("selftest", help="checks whether doc-guard works correctly on this computer")
    a = ap.parse_args(argv)
    if a.cmd == "selftest":
        from .gateway.server import data_dir
        from .selftest import run
        return run(data_dir())
    if a.cmd == "mcp":
        from .gateway.mcp_server import main as mcp
        mcp()
        return 0
    if a.cmd == "gateway":
        from .gateway.server import serve
        serve(a.port, not a.no_browser)
        return 0
    if a.cmd == "web":
        from .web import serve
        serve(a.port, not a.no_browser)
        return 0

    files = []
    for p in a.paths:
        if p.is_dir():
            files += sorted(f for f in p.rglob("*") if f.suffix.lower() in EXTENSIONS and not f.name.startswith("~$"))
        elif p.is_file():
            files.append(p)
        else:
            ap.error(f"not found: {p}")
    if not files:
        print("No matching files found (PDF, DOCX, JPG, PNG, WEBP, TIFF, GIF, BMP).")
        return 2
    a.out.mkdir(parents=True, exist_ok=True)
    worst = 0
    with ThreadPoolExecutor(2) as pool:
        for f, (rep, html) in zip(files, pool.map(scan_file, files)):
            stem = f"{f.stem}_{rep['sha256'][:8]}"
            (a.out / f"{stem}.html").write_text(html, encoding="utf-8")
            (a.out / f"{stem}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"{rep['label']:<22} {f}")
            worst = max(worst, {"cleared": 0, "note": 0, "quarantine": 1, "not_scannable": 2}[rep["status"]])
    print(f"Reports: {a.out.resolve()}")
    return worst


if __name__ == "__main__":
    raise SystemExit(main())
