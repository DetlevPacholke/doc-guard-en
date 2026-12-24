"""Gateway as a local service: review interface (sign-in) and REST access /v1 (access key)."""
from __future__ import annotations

import csv
import io
import os
import platform
import re
import secrets
import shutil
import socket
import tempfile
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import Body, Depends, FastAPI, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .. import RULES_VERSION, __version__, content, limits as L
from ..engine import scan_file
from ..scanners import unicode_
from . import portal
from .store import HELD, OPTIONS, ORIGINALS, REJECTED, RELEASED, RUNNING, WAITING, Store, GatewayError, _found, public_name

STATIC = Path(__file__).parent / "static"
FILES = {"app.js": STATIC / "app.js", "gateway.css": STATIC / "gateway.css", "app.css": STATIC.parent.parent / "static" / "app.css"}
COOKIE = "docguard_gateway"  # cookies are shared across ports, so the name is specific
MAX_WAITING = 500
FAILS, LOCK_SECONDS = 5, 300
DECISIONS = {"release", "reject", "withdraw", "recheck"}


def public_host(url: str) -> str:
    """Host name from DOCGUARD_PUBLIC_URL. HTTPS only from outside, otherwise passwords would cross the network unprotected."""
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or "*" in u.hostname:
        raise SystemExit("DOCGUARD_PUBLIC_URL must be an https address, for example https://gateway.company.lan")
    return u.hostname


def data_dir() -> Path:
    return Path(os.environ.get("DOCGUARD_GATEWAY") or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "doc-guard-en" / "gateway")


def create_app(root: Path, public_url: str = "", portal_key: bytes | None = None, portal_home: str = "") -> FastAPI:
    hosts = ["127.0.0.1", "localhost"] + ([public_host(public_url)] if public_url else [])
    store = Store(root)
    pool = ThreadPoolExecutor(2)
    setup_code, code_file = secrets.token_urlsafe(16), root / "setup-code.txt"
    if store.has_users():
        code_file.unlink(missing_ok=True)
    else:
        code_file.write_text(setup_code, encoding="utf-8")  # a service has no window that could show the code
    fails: dict[str, list[float]] = {}
    fail_lock, test_lock, started = threading.Lock(), threading.Lock(), time.time()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.state.store, app.state.pool, app.state.setup_code = store, pool, setup_code

    @app.exception_handler(GatewayError)
    async def known(_, e: GatewayError):
        return JSONResponse({"detail": str(e)}, e.code)

    @app.middleware("http")
    async def headers(request, call_next):
        r = await call_next(request)
        r.headers.setdefault("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                             "frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        r.headers.update({"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        return r

    # ---- scanning ----
    def work(doc: str):
        try:
            if not store.start(doc):
                return
            data = store.vault.read(ORIGINALS, doc, "original")
            if data is None:
                raise OSError("original is missing")
            d = store.get(doc)
            # The scanner needs a file. It is unencrypted in the temp folder only while the scan runs.
            with tempfile.TemporaryDirectory(prefix="docguard-", ignore_cleanup_errors=True) as tmp:
                src = Path(tmp) / "received.bin"
                src.write_bytes(data)
                rep, html = scan_file(src, d["name"])
            if rep["sha256"] != d["sha256"]:
                raise OSError("file was changed")
            store.finish(doc, rep, html)
        except Exception as e:  # when in doubt, no release
            try:
                store.finish(doc, {"status": "not_scannable", "label": "Not scannable", "errors": [type(e).__name__], "findings": [],
                                   "visible_text": ""}, "<p>The scan was stopped by an internal error.</p>")
            except Exception:
                pass  # stays "running" and is scanned again at the next start

    def take(file: UploadFile, area: str, source: str) -> str:
        if len(store.unfinished()) >= MAX_WAITING:
            raise HTTPException(429, "Too many documents are waiting to be scanned. Please try again later.")
        types, mb = store.option("types"), store.option("max_mb")
        if len(types) < len(OPTIONS["types"][0]) and Path(file.filename or "").suffix.lower() not in types:
            raise HTTPException(415, "This file type is not allowed. Allowed: " + ", ".join(t[1:].upper() for t in types))
        limit = min(L.MAX_FILE_BYTES, mb * 1024 * 1024)
        data = file.file.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(413, f"File is larger than {mb} MB")
        doc = store.add(data, file.filename or "Document", area, source)
        pool.submit(work, doc)
        return doc

    # ---- sign-in ----
    def who(request: Request) -> dict | None:
        """Portal or own sign-in. An invalid portal header never falls back to the cookie."""
        signed = request.headers.get(portal.HEADER)
        if signed is None:
            return store.session(request.cookies.get(COOKIE, ""))
        query = request.scope["query_string"].decode("latin-1")
        path = request.scope["raw_path"].decode("latin-1") + ("?" + query if query else "")
        found = portal.verify(portal_key, signed, request.method, path) if portal_key else None
        u = store.portal_user(*found) if found else None
        if u:
            code_file.unlink(missing_ok=True)
        return u

    def user(request: Request) -> dict:
        u = who(request)
        if not u:
            raise HTTPException(401, "Please sign in.")
        if request.method != "GET" and not secrets.compare_digest(request.headers.get("x-csrf", "").encode(), u["csrf"].encode()):
            raise HTTPException(403, "Session expired. Please reload the page.")
        return u

    def admin(u: dict = Depends(user)) -> dict:
        if u["role"] != "admin":
            raise HTTPException(403, "This requires the administrator role.")
        return u

    def reviewer(u: dict = Depends(user)) -> dict:
        if u["role"] not in ("reviewer", "admin"):
            raise HTTPException(403, "This requires the reviewer role.")
        return u

    def visible(doc: str, u: dict) -> dict:
        """Other areas, and for readers everything that is blocked, look as if they did not exist."""
        d = store.get(doc)
        if u["areas"] and d["area"] not in u["areas"] or u["role"] == "reader" and d["state"] != RELEASED:
            raise HTTPException(404, "Document not found")
        return d

    def throttled(name: str, check):
        """At most five failed attempts in five minutes per name. An attempt counts before it is checked, even with parallel requests."""
        key = name.strip().lower()[:60]
        with fail_lock:
            for k in [k for k, v in fails.items() if v[-1] < time.time() - LOCK_SECONDS]:
                del fails[k]
            recent = [t for t in fails.get(key, []) if t > time.time() - LOCK_SECONDS]
            if len(recent) >= FAILS:
                raise HTTPException(429, "Too many failed attempts. Please wait five minutes.")
            fails[key] = recent + [time.time()]
        result = check()
        if result:
            with fail_lock:
                fails.pop(key, None)
        return result

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (STATIC / "index.html").read_text(encoding="utf-8").replace("{{version}}", __version__)

    @app.get("/static/{name}")
    def static(name: str):
        if name not in FILES:
            raise HTTPException(404)
        return FileResponse(FILES[name])

    @app.get("/api/me")
    def me(request: Request):
        u = who(request) or {}
        areas = [a for a in store.areas() if not u.get("areas") or a in u["areas"]] if u else []
        return {"setup": not u and not store.has_users(), "name": u.get("name"), "role": u.get("role"), "csrf": u.get("csrf"),
                "portal": u.get("portal", False), "portalHome": portal_home if u.get("portal") else "", "areas": areas, "restricted": bool(u.get("areas")),
                "types": store.option("types") if u else [], "maxMb": store.option("max_mb") if u else 0}

    @app.post("/api/setup")
    def setup(name: str = Body(), password: str = Body(), code: str = Body()):
        if store.has_users():
            raise HTTPException(409, "Setup has already been completed.")
        if not throttled("setup", lambda: secrets.compare_digest(code.strip().encode(), setup_code.encode())):
            raise HTTPException(403, "The setup code is wrong. It is shown in the program window and in the file setup-code.txt in the store.")
        store.add_user(name, password, "admin", "", first=True)
        code_file.unlink(missing_ok=True)
        return {"ok": True}

    @app.post("/api/login")
    def login(response: Response, name: str = Body(), password: str = Body()):
        got = throttled(name, lambda: store.login(name, password))
        if not got:
            store.log("unknown", "sign-in failed", "", name[:60])
            raise HTTPException(401, "Name or password is wrong.")
        response.set_cookie(COOKIE, got[0], httponly=True, samesite="strict", path="/", secure=bool(public_url))
        return {"ok": True}

    @app.post("/api/logout")
    def logout(request: Request, response: Response, u: dict = Depends(user)):
        if not u["portal"]:
            store.logout(request.cookies[COOKIE])
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.post("/api/password")
    def password(old_password: str = Body(), new_password: str = Body(), u: dict = Depends(user)):
        if u["portal"]:
            raise HTTPException(409, "This account signs in through the portal.")
        if not throttled(u["name"], lambda: store.check_password(u["name"], old_password)):
            raise HTTPException(403, "The current password is wrong.")
        store.set_password(u["id"], new_password, u["name"])
        return {"ok": True}

    # ---- documents for people ----
    VIEWS = {"open": (HELD,), "scanning": (WAITING, RUNNING), "released": (RELEASED,), "rejected": (REJECTED,), "all": ()}

    def query(u: dict, view: str, area: str, search: str, since: str, until: str) -> dict:
        if view not in VIEWS or any(x and not re.fullmatch(r"\d{4}-\d\d-\d\d", x) for x in (since, until)):
            raise HTTPException(422, "Invalid filter")
        states = (RELEASED,) if u["role"] == "reader" else VIEWS[view]
        return {"states": states, "area": area or None, "areas": u["areas"], "text": search, "since": since, "until": until}

    @app.get("/api/documents")
    def documents(view: str = "open", offset: int = 0, area: str = "", search: str = "", since: str = "", until: str = "", u: dict = Depends(user)):
        if not 0 <= offset < 1 << 40:
            raise HTTPException(422, "Unknown view")
        docs = store.list(**query(u, view, area, search, since, until), limit=101, offset=offset)
        if u["role"] == "reader":  # readers learn nothing about documents held back, not even how many there are
            return {"documents": [public(d) | {"area": d["area"], "state": d["state"], "result": None, "status": None} for d in docs[:100]],
                    "more": len(docs) > 100, "open": 0, "scanning": 0}
        return {"documents": docs[:100], "more": len(docs) > 100, "open": store.count(HELD, areas=u["areas"]),
                "scanning": store.count(WAITING, RUNNING, areas=u["areas"])}

    @app.get("/api/overview")
    def overview(u: dict = Depends(reviewer)):
        return store.stats(u["areas"])

    @app.post("/api/documents", status_code=202)
    def upload(file: UploadFile, area: str = Form("General"), u: dict = Depends(reviewer)):
        if u["areas"] and area.strip() not in u["areas"]:
            raise HTTPException(403, "You have no permission for this area.")
        return {"id": take(file, area.strip(), u["name"])}

    @app.get("/api/documents/{doc}")
    def document(doc: str, u: dict = Depends(user)):
        d = visible(doc, u)
        if u["role"] == "reader":
            return {**public(d), "area": d["area"], "state": d["state"], "text": store.released_text(doc)}
        return {**d, "text": store.preview(doc), "history": store.history(doc), "duplicates": store.twins(doc, u["areas"]),
                "fourEyes": store.option("four_eyes")}

    @app.get("/api/documents/{doc}/original")
    def original(doc: str, u: dict = Depends(reviewer)):
        d = visible(doc, u)
        data = store.vault.read(ORIGINALS, doc, "original")
        if data is None:
            raise HTTPException(404, "Original not available")
        store.log(u["name"], "original downloaded", doc)
        # always as a download and never with the real type, so that the browser does not open third-party content
        return Response(data, media_type="application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(d['name'], safe='')}"})

    def act(doc: str, action: str, reason: str, u: dict) -> str:
        visible(doc, u)
        if action == "delete":
            admin(u)
            store.delete(doc, u["name"])
            return "deleted"
        if action == "recheck":
            store.recheck(doc, u["name"])
            pool.submit(work, doc)
            return WAITING
        return store.decide(doc, action, reason, u["name"])

    @app.post("/api/documents/{doc}/{action}")
    def decide(doc: str, action: str, reason: str = Body("", embed=True), u: dict = Depends(reviewer)):
        visible(doc, u)
        if action not in DECISIONS:
            raise HTTPException(404)
        return {"ok": True, "state": act(doc, action, reason, u)}

    @app.post("/api/bulk")
    def bulk(ids: list[str] = Body(), action: str = Body(), reason: str = Body(""), u: dict = Depends(reviewer)):
        """Bulk actions. Releasing is missing on purpose: a person should look at every single text."""
        if action not in ("reject", "recheck", "delete") or not 1 <= len(ids) <= 100:
            raise HTTPException(422, "This bulk action does not exist.")
        if action == "delete":
            admin(u)
        done, failed = 0, []
        for doc in dict.fromkeys(ids):
            try:
                act(doc, action, reason, u)
                done += 1
            except (GatewayError, HTTPException) as e:
                failed.append({"id": doc, "reason": str(e) if isinstance(e, GatewayError) else e.detail})
        return {"done": done, "errors": failed}

    @app.delete("/api/documents/{doc}")
    def delete(doc: str, u: dict = Depends(admin)):
        act(doc, "delete", "", u)
        return {"ok": True}

    @app.post("/api/text_check")
    def check_text(text: str = Body(embed=True, max_length=200_000), u: dict = Depends(reviewer)):
        """Checks pasted text with the text rules. Nothing is stored."""
        return {"hits": [{"rule": k, "snippet": t} for k, t in content.hits(text)] + [{"rule": k, "snippet": ""} for k in content.markers(text)],
                "invisible": [{"rule": f.technique, "snippet": f.text[:500]} for f in unicode_.scan(text, "Text")],
                "terms": _found(store.option("terms"), text)}

    def table(name: str, head: list[str], rows) -> Response:
        """CSV for spreadsheets. Cells that would count as a formula there are defused."""
        out = io.StringIO()
        w = csv.writer(out, delimiter=",")
        w.writerow(head)
        for row in rows:
            cells = ["" if c is None else str(c) for c in row]
            w.writerow(["'" + c if c[:1] in ("=", "+", "-", "@", "\t", "\r") else c for c in cells])
        return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/export/documents.csv")
    def export_docs(view: str = "all", area: str = "", search: str = "", since: str = "", until: str = "", u: dict = Depends(reviewer)):
        keys = ["id", "name", "area", "state", "result", "findings", "size", "sha256", "source", "received", "decided_by", "decided_at", "reason"]
        docs = store.list(**query(u, view, area, search, since, until), limit=20_000)
        store.log(u["name"], "document list exported", "", f"{len(docs)} entries")
        return table("documents.csv", keys, ([d[k] for k in keys] for d in docs))

    @app.get("/api/export/audit_log.csv")
    def export_log(search: str = "", u: dict = Depends(admin)):
        rows = store.protocol(100_000, None, search)
        store.log(u["name"], "audit log exported", "", f"{len(rows)} entries")
        keys = ["seq", "time", "who", "action", "document", "detail"]
        return table("audit_log.csv", keys, ([e[k] for k in keys] for e in rows))

    @app.get("/report/{doc}")
    def report(doc: str, u: dict = Depends(reviewer)):
        visible(doc, u)
        html = store.vault.read(ORIGINALS, doc, "report.html")
        if html is None:
            raise HTTPException(404, "Report not ready yet")
        return HTMLResponse(html, headers={"Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
                                           "frame-ancestors 'self'; sandbox allow-modals"})

    # ---- administration ----
    @app.get("/api/admin")
    def management(u: dict = Depends(admin)):
        return {"users": store.users(), "clients": store.clients(), "retention": store.option("retention_days"),
                "options": store.options(), "allTypes": OPTIONS["types"][0], "areas": store.areas(), "portal": portal_key is not None}

    @app.post("/api/users")
    def add_user(name: str = Body(), password: str = Body(), role: str = Body(), areas: list[str] = Body([]), u: dict = Depends(admin)):
        store.add_user(name, password, role, u["name"], areas=areas)
        return {"ok": True}

    @app.post("/api/users/{uid}")
    def edit_user(uid: int, role: str = Body(), areas: list[str] = Body([]), u: dict = Depends(admin)):
        store.set_user(uid, role, areas, u["name"])
        return {"ok": True}

    @app.post("/api/users/{uid}/password")
    def reset_password(uid: int, password: str = Body(embed=True), u: dict = Depends(admin)):
        store.reset_password(uid, password, u["name"])
        return {"ok": True}

    @app.post("/api/options")
    def options(values: dict = Body(embed=True), u: dict = Depends(admin)):
        store.set_options(values, u["name"])
        return {"deleted": store.expire() if "retention_days" in values else 0}

    @app.get("/api/system")
    def system(u: dict = Depends(admin)):
        from .. import ocr
        disk = shutil.disk_usage(root)
        return {"version": __version__, "rules": RULES_VERSION, "python": platform.python_version(), "system": platform.platform(),
                "ocr": bool(ocr.available()), "uptime": int(time.time() - started), "queue": store.count(WAITING, RUNNING),
                "store": sum(f.stat().st_size for f in root.rglob("*") if f.is_file()), "free": disk.free, "portal": portal_key is not None,
                "timeout": L.TIMEOUT_SECONDS // 60, "pages": L.MAX_PAGES}

    @app.post("/api/system/selftest")
    def selftest(u: dict = Depends(admin)):
        from ..selftest import checks
        if not test_lock.acquire(blocking=False):
            raise HTTPException(409, "The self-test is already running.")
        try:
            out = [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks()]
        finally:
            test_lock.release()
        store.log(u["name"], "self-test", "", "passed" if all(x["ok"] for x in out) else "with errors")
        return {"results": out}

    @app.post("/api/users/{uid}/active")
    def user_active(uid: int, active: bool = Body(embed=True), u: dict = Depends(admin)):
        store.set_active(uid, active, u["name"])
        return {"ok": True}

    @app.post("/api/clients")
    def add_client(name: str = Body(), permission: str = Body(), area: str = Body(), days: int = Body(0), u: dict = Depends(admin)):
        return {"key": store.add_client(name, permission, area.strip(), u["name"], days)}

    @app.delete("/api/clients/{cid}")
    def revoke(cid: int, u: dict = Depends(admin)):
        store.revoke_client(cid, u["name"])
        return {"ok": True}

    @app.post("/api/retention")
    def retention(days: int = Body(embed=True), u: dict = Depends(admin)):
        store.set_retention(days, u["name"])
        return {"deleted": store.expire()}

    @app.get("/api/audit_log")
    def protocol(before: int | None = None, search: str = "", u: dict = Depends(admin)):
        return {"entries": store.protocol(200, before, search), "intact": store.protocol_intact()}

    # ---- REST for programs and AI ----
    def client(authorization: str = Header("")) -> dict:
        kind, _, token = authorization.partition(" ")
        c = store.client(token.strip()) if kind.lower() == "bearer" and token else None
        if not c:
            raise HTTPException(401, "Access key is missing or invalid.", {"WWW-Authenticate": "Bearer"})
        return {**c, "source": f"Access {c['id']}: {c['name']}"}

    def reader(c: dict = Depends(client)) -> dict:
        if c["permission"] != "read":
            raise HTTPException(403, "This access may not read texts.")
        return c

    def public(d: dict) -> dict:
        return {"id": d["id"], "name": public_name(d["name"], d["id"]), "received": d["received"], "characters": d["text_length"],
                "fully_scanned": bool(d["complete"])}

    def released(doc: str, c: dict) -> dict:
        # Same answer for unknown, other area and blocked: the AI learns nothing about documents held back.
        d = next(iter(store.list((RELEASED,), c["area"], doc=doc)), None)
        if not d:
            raise HTTPException(404, "No released document with this ID.")
        return d

    @app.post("/v1/documents", status_code=202)
    def rest_submit(file: UploadFile, c: dict = Depends(client)):
        if c["permission"] != "submit":
            raise HTTPException(403, "This access may not submit anything.")
        return {"id": take(file, c["area"], c["source"]), "state": WAITING}

    @app.get("/v1/documents")
    def rest_list(offset: int = 0, c: dict = Depends(client)):
        if not 0 <= offset < 1 << 40:
            raise HTTPException(422, "Invalid value for offset")
        if c["permission"] == "submit":
            docs = store.list(area=c["area"], source=c["source"], limit=101, offset=offset)
            out = [{"id": d["id"], "state": d["state"], "received": d["received"]} for d in docs]
        else:
            out = [public(d) for d in store.list((RELEASED,), c["area"], limit=101, offset=offset)]
        return {"documents": out[:100], "more": len(out) > 100}

    @app.get("/v1/documents/{doc}")
    def rest_state(doc: str, c: dict = Depends(client)):
        if c["permission"] == "submit":
            d = next(iter(store.list(area=c["area"], source=c["source"], doc=doc)), None)
            if not d:
                raise HTTPException(404, "Document not found")
            return {"id": doc, "state": d["state"], "received": d["received"]}
        return public(released(doc, c))

    @app.get("/v1/documents/{doc}/text")
    def rest_text(doc: str, c: dict = Depends(reader)):
        d = released(doc, c)
        text = store.released_text(doc)
        store.log(c["source"], "text delivered", doc)
        return {**public(d), "text": text}

    def tidy():
        store.expire()
        timer = threading.Timer(3600, tidy)
        timer.daemon = True
        timer.start()
        app.state.timer = timer

    tidy()
    for doc in store.unfinished():
        pool.submit(work, doc)
    return app


def serve(port: int, open_browser: bool = True) -> None:
    import uvicorn
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"Port {port} is in use. Is the gateway already running? Otherwise: --port {port + 1}")
    data, public = data_dir(), os.environ.get("DOCGUARD_PUBLIC_URL", "")
    key_file = os.environ.get("DOCGUARD_PORTAL_KEY", "")
    app = create_app(data, public, portal.load_key(key_file) if key_file else None, os.environ.get("DOCGUARD_PORTAL_HOME", ""))
    url = f"http://127.0.0.1:{port}/"
    print(f"Gateway running: {url}{f" (from outside: {public})" if public else ""}\nEncrypted store: {data}\nStop with Ctrl+C or by closing the window.")
    if not app.state.store.has_users():
        print(f"\nFirst-time setup. Setup code: {app.state.setup_code}")
    if open_browser:
        threading.Timer(1.0, webbrowser.open, (url,)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
