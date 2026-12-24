"""Local web interface. Reachable on this computer only (127.0.0.1)."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, limits as L
from .engine import scan_file

STATIC = Path(__file__).parent / "static"
ID_CHARS = set("0123456789abcdef")


def create_app(data: Path) -> FastAPI:
    data.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(24)   # prevents access by other websites
    pool = ThreadPoolExecutor(2)
    jobs: dict[str, dict] = {}
    lock = threading.Lock()

    for d in data.iterdir():            # earlier reports; remove leftovers of aborted scans
        meta = d / "job.json"
        if len(d.name) == 32 and set(d.name) <= ID_CHARS and d.is_dir():
            if meta.is_file() and (d / "report.html").is_file():
                jobs[d.name] = json.loads(meta.read_text(encoding="utf-8"))
            else:
                shutil.rmtree(d, ignore_errors=True)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.state.token, app.state.pool = token, pool

    @app.middleware("http")
    async def headers(request, call_next):
        r = await call_next(request)
        r.headers.setdefault("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["Cache-Control"] = "no-store"
        return r

    def guard(x_token: str = Header("")):
        if not secrets.compare_digest(x_token.encode(), token.encode()):
            raise HTTPException(403, "Session expired. Please reload the page.")

    def job_dir(job_id: str) -> Path:
        if job_id not in jobs:
            raise HTTPException(404, "Report not found")
        return data / job_id

    def work(job_id: str, src: Path):
        d = data / job_id
        job = jobs[job_id]
        job["state"] = "running"
        try:
            rep, html = scan_file(src, job["name"])
            job.update(state="done", status=rep["status"], label=rep["label"], count=sum(f["severity"] != "info" for f in rep["findings"]))
            (d / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
            (d / "report.html").write_text(html, encoding="utf-8")
            (d / "job.json").write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            job.update(state="error", status="not_scannable", label="Not scannable", count=0,
                       error=f"Internal error ({type(e).__name__})")
        finally:
            src.unlink(missing_ok=True)  # do not keep the uploaded copy

    @app.get("/", response_class=HTMLResponse)
    def index():
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        return page.replace("{{token}}", token).replace("{{version}}", __version__)

    @app.get("/static/{name}")
    def static(name: str):
        if name not in ("app.js", "app.css"):
            raise HTTPException(404)
        return FileResponse(STATIC / name)

    @app.get("/api/jobs", dependencies=[Depends(guard)])
    def list_jobs():
        return sorted(({**j, "id": i} for i, j in list(jobs.items())), key=lambda j: j["created"], reverse=True)

    @app.post("/api/jobs", dependencies=[Depends(guard)], status_code=202)
    def upload(file: UploadFile):
        job_id = secrets.token_hex(16)
        d = data / job_id
        d.mkdir()
        src, size = d / "upload.bin", 0
        with src.open("wb") as out:
            while block := file.file.read(1 << 20):
                size += len(block)
                if size > L.MAX_FILE_BYTES:
                    break
                out.write(block)
        if size > L.MAX_FILE_BYTES:
            shutil.rmtree(d, ignore_errors=True)
            raise HTTPException(413, f"File is larger than {L.MAX_FILE_BYTES // 1024 // 1024} MB")
        name = (file.filename or "Document").replace("\\", "/").rsplit("/", 1)[-1][:200]
        with lock:
            jobs[job_id] = {"name": name, "state": "waiting", "created": datetime.now().isoformat(timespec="microseconds")}
        pool.submit(work, job_id, src)
        return {"id": job_id}

    @app.delete("/api/jobs/{job_id}", dependencies=[Depends(guard)])
    def delete(job_id: str):
        d = job_dir(job_id)
        if jobs[job_id]["state"] in ("waiting", "running"):
            raise HTTPException(409, "Scan is still running")
        shutil.rmtree(d)
        with lock:
            jobs.pop(job_id, None)
        return {"ok": True}

    @app.get("/report/{job_id}")
    def show_report(job_id: str):
        f = job_dir(job_id) / "report.html"
        if not f.is_file():
            raise HTTPException(404, "Report not ready yet")
        return FileResponse(f, media_type="text/html", headers={
            "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox allow-modals"})

    @app.get("/report/{job_id}/json")
    def show_json(job_id: str):
        f = job_dir(job_id) / "report.json"
        if not f.is_file():
            raise HTTPException(404, "Report not ready yet")
        return FileResponse(f, media_type="application/json", filename=f"scan-report-{job_id[:8]}.json")

    return app


def serve(port: int, open_browser: bool = True) -> None:
    import uvicorn
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"Port {port} is in use. Is doc-guard already running? Otherwise: --port {port + 1}")
    data = Path(os.environ.get("DOCGUARD_DATA") or Path(__file__).resolve().parent.parent / "data")
    url = f"http://127.0.0.1:{port}/"
    print(f"doc-guard running: {url}\nReports are stored in: {data}\nStop with Ctrl+C or by closing the window.")
    if open_browser:
        threading.Timer(1.0, webbrowser.open, (url,)).start()
    uvicorn.run(create_app(data), host="127.0.0.1", port=port, log_level="warning")
