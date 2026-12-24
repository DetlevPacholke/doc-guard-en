import time

import pytest
from fastapi.testclient import TestClient

from docguard.web import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "data")
    with TestClient(app, base_url="http://127.0.0.1") as c:
        c.h = {"X-Token": app.state.token}
        c.data = tmp_path / "data"
        yield c
    app.state.pool.shutdown()


def upload(c, path, name=None):
    r = c.post("/api/jobs", headers=c.h, files={"file": (name or path.name, path.read_bytes())})
    assert r.status_code == 202, r.text
    for _ in range(300):
        j = next(x for x in c.get("/api/jobs", headers=c.h).json() if x["id"] == r.json()["id"])
        if j["state"] in ("done", "error"):
            return j
        time.sleep(0.1)
    raise AssertionError("Timed out")


def test_workflow(client, files):
    j = upload(client, files[0] / "A_white.pdf", "../../evil_ä.pdf")
    assert (j["name"], j["status"]) == ("evil_ä.pdf", "quarantine")
    assert not list(client.data.rglob("upload.bin"))
    r = client.get(f"/report/{j['id']}")
    assert "100 out of 100" in r.text and "sandbox" in r.headers["content-security-policy"]
    assert client.get(f"/report/{j['id']}/json").json()["status"] == "quarantine"
    # reports survive a restart
    again = TestClient(create_app(client.data), base_url="http://127.0.0.1")
    assert again.get(f"/report/{j['id']}").status_code == 200
    assert client.delete(f"/api/jobs/{j['id']}", headers=client.h).status_code == 200
    assert client.get(f"/report/{j['id']}").status_code == 404 and not list(client.data.iterdir())


def test_access_protection(client, files):
    f = {"file": ("x.pdf", b"x")}
    assert client.post("/api/jobs", files=f).status_code == 403
    assert client.get("/api/jobs", headers={"X-Token": "wrong"}).status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/report/..%2f..%2fx").status_code == 404
    assert client.get("/static/..%2fweb.py").status_code == 404


def test_size_limit(client, monkeypatch):
    monkeypatch.setattr("docguard.limits.MAX_FILE_BYTES", 10)
    r = client.post("/api/jobs", headers=client.h, files={"file": ("x.pdf", b"x" * 50)})
    assert r.status_code == 413 and not list(client.data.iterdir())
