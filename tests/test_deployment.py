"""Operation on a network: behind an HTTPS proxy with a path, as a portal puts in front."""
import asyncio
import datetime
import http.client
import http.server
import ipaddress
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docguard import engine
from docguard.gateway import server
from docguard.gateway.mcp_server import build

PW, URL = "only-for-testing-1", "https://gateway.company.lan"
STATIC = Path(server.__file__).parent / "static"


def stop(app):
    app.state.timer.cancel()
    app.state.pool.shutdown()
    app.state.store.close()


def test_public_address(tmp_path):
    app = server.create_app(tmp_path / "s", URL)
    try:
        code = (tmp_path / "s" / "setup-code.txt").read_text()
        c = TestClient(app, base_url=URL)
        assert c.get("/", headers={"Host": "other.company.lan"}).status_code == 400
        assert c.post("/api/setup", json={"name": "Alice", "password": PW, "code": code}).status_code == 200
        assert not (tmp_path / "s" / "setup-code.txt").exists()
        cookie = c.post("/api/login", json={"name": "Alice", "password": PW}).headers["set-cookie"].lower()
        assert "secure" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    finally:
        stop(app)


@pytest.mark.parametrize("url", ["http://gateway.company.lan", "https://", "gateway.company.lan", "https://*.company.lan"])
def test_https_only_from_outside(url):
    with pytest.raises(SystemExit):
        server.public_host(url)
    if not url.startswith("https://*"):
        with pytest.raises(SystemExit):
            build(url, "x")


def test_interface_without_absolute_paths():
    """Portals often add a path in front. Absolute paths would then lead nowhere."""
    for f in ("index.html", "app.js"):
        assert not re.search(r"""["'(]/(api|report|static|v1)""", (STATIC / f).read_text(encoding="utf-8")), f


def certificate(d):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ec
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Test")])
    pub = key.public_key()
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(pub).serial_number(1)
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(True, None), True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(pub), False).sign(key, hashes.SHA256()))
    (d / "c.pem").write_bytes(cert.public_bytes(ser.Encoding.PEM))
    (d / "k.pem").write_bytes(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    return d / "c.pem", d / "k.pem"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def portal(tmp_path, monkeypatch):
    """https://127.0.0.1:<port>/portal/gateway/ -> gateway, plus /redirect as the sign-in page of a portal."""
    import uvicorn
    monkeypatch.setattr(server, "scan_file", lambda p, n=None, t=None: ({
        "status": "cleared", "label": "Cleared", "errors": [], "findings": [], "visible_text": "Text from the portal", "sha256": engine._sha256(p)}, "<p>B</p>"))
    inner, outer, seen = free_port(), free_port(), []
    app = server.create_app(tmp_path / "s", f"https://127.0.0.1:{outer}/portal/gateway/")
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=inner, log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()

    class Proxy(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def handle_any(self):
            if self.path.startswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", f"https://127.0.0.1:{outer}/elsewhere")
                self.end_headers()
                return
            if not self.path.startswith("/portal/gateway/"):
                seen.append(self.path)
                self.send_error(404)
                return
            up = http.client.HTTPConnection("127.0.0.1", inner)
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            up.request(self.command, self.path[len("/portal/gateway"):], body, dict(self.headers))
            r = up.getresponse()
            data = r.read()
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() not in ("transfer-encoding", "connection", "date", "server"):
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
        do_GET = do_POST = do_DELETE = handle_any

    cert, key = certificate(tmp_path)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    web = http.server.ThreadingHTTPServer(("127.0.0.1", outer), Proxy)
    web.socket = ctx.wrap_socket(web.socket, server_side=True)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    yield f"https://127.0.0.1:{outer}", cert, app.state.store, seen
    web.shutdown()
    web.server_close()
    srv.should_exit = True
    time.sleep(0.3)
    stop(app)


def mcp_list(url, token, cert=None):
    """Starts only the single file mcp_server.py, as on another computer."""
    from mcp.client.client import Client
    from mcp.client.stdio import StdioServerParameters, stdio_client
    env = {**os.environ, "DOCGUARD_TOKEN": token, "DOCGUARD_URL": url, **({"SSL_CERT_FILE": str(cert)} if cert else {})}

    async def talk():
        params = StdioServerParameters(command=sys.executable, args=[str(Path(server.__file__).with_name("mcp_server.py"))], env=env)
        async with Client(stdio_client(params)) as c:
            return (await c.call_tool("list_documents", {})).content[0].text
    return asyncio.run(asyncio.wait_for(talk(), 40))


def test_through_the_portal(portal):
    import httpx
    base, cert, store, seen = portal
    store.add_user("Alice", PW, "admin", "")
    with httpx.Client(base_url=base + "/portal/gateway/", verify=ssl.create_default_context(cafile=str(cert))) as c:
        page = c.get("").text
        for link in re.findall(r'(?:href|src)="([^"#]+)"', page):
            assert c.get(link).status_code == 200, link
        assert c.post("api/login", json={"name": "Alice", "password": PW}).status_code == 200
        c.headers["X-CSRF"] = c.get("api/me").json()["csrf"]
        doc = c.post("api/documents", files={"file": ("a.pdf", b"x")}, data={"area": "HR"}).json()["id"]
        for _ in range(100):
            if store.get(doc)["state"] == "released":
                break
            time.sleep(0.05)
        assert c.get(f"report/{doc}").status_code == 200
    token = store.add_client("AI", "read", "HR", "Alice")
    assert doc in mcp_list(base + "/portal/gateway", token, cert)
    assert "certificate" in mcp_list(base + "/portal/gateway", token)          # unknown certificate: no connection
    assert mcp_list(base + "/redirect", token, cert).startswith("ERROR")     # the key does not follow a redirect
    assert not seen


def test_selftest():
    r = subprocess.run([sys.executable, "-m", "docguard", "selftest"], cwd=engine.ROOT, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0 and "ERROR" not in r.stdout, r.stdout + r.stderr
