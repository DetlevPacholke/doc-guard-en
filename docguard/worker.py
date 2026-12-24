"""Scans exactly one file in a process of its own. Called by engine.py only."""
import json
import sys
from pathlib import Path

from . import limits as L
from .model import NotScannable, ScanResult
from .policy import decide
from .scanners.image import is_image


def _offline(event, args):
    """Second safeguard: the scan process must not open any connection to the outside."""
    if event == "socket.getaddrinfo" or event == "socket.connect" and not (
            isinstance(args[1], tuple) and args[1][0] in ("127.0.0.1", "::1")):
        raise OSError("Network access is blocked in the scan process")


def main(src: Path, out: Path) -> None:
    try:
        with src.open("rb") as fh:
            head = fh.read(1024)
        if is_image(head):
            from .scanners import image as scanner
        elif head[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftypavif"):
            raise NotScannable("HEIC and AVIF are not supported. Please save as JPG or PNG")
        elif b"%PDF-" in head:
            from .scanners import pdf as scanner
        elif head[:4] == b"PK\x03\x04":
            from .scanners import docx as scanner
        else:
            raise NotScannable("File type is not supported (only PDF, DOCX and images)")
        r = scanner.scan(src, out)
    except NotScannable as e:
        r = ScanResult(errors=[str(e)])
    except Exception as e:  # any unexpected error prevents a release
        r = ScanResult(errors=[f"Internal scan error ({type(e).__name__})"])
    verdict = decide(r)
    data = {**r.to_dict(), **verdict}
    (out / "result.json").write_text(json.dumps(data, ensure_ascii=True), encoding="utf-8")


if __name__ == "__main__":
    sys.addaudithook(_offline)
    main(Path(sys.argv[1]), Path(sys.argv[2]))
