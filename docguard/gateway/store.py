"""Database and rules of the gateway: documents, states, users, clients, audit log."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import EXTENSIONS, content
from ..scanners import unicode_
from .vault import Vault

WAITING, RUNNING, HELD, RELEASED, REJECTED = "waiting", "running", "quarantine", "released", "rejected"
ORIGINALS, OUTBOX = "originals", "released"   # Only OUTBOX ever supplies anything to an AI.
SESSION_HOURS = 8
ROLES = ("reader", "reviewer", "admin")
AREA = re.compile(r"[\w .\-]{1,60}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY, name TEXT, area TEXT, sha256 TEXT, size INTEGER, state TEXT,
  status TEXT, result TEXT, findings INTEGER, complete INTEGER, text_length INTEGER, source TEXT, received TEXT,
  decided_by TEXT, decided_at TEXT, reason TEXT);
CREATE INDEX IF NOT EXISTS doc_state ON documents(state, area);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, password TEXT, role TEXT, active INTEGER);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER, csrf TEXT, expires REAL);
CREATE TABLE IF NOT EXISTS clients(id INTEGER PRIMARY KEY, name TEXT, token TEXT UNIQUE, permission TEXT, area TEXT, active INTEGER,
  created TEXT, last_used TEXT);
CREATE TABLE IF NOT EXISTS audit_log(seq INTEGER PRIMARY KEY, time TEXT, who TEXT, action TEXT, document TEXT, detail TEXT, seal TEXT);
CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, value TEXT);
"""


# Columns added later. Older stores are extended at start, existing data is kept.
COLUMNS = (("documents", "note", "TEXT"), ("documents", "marks", "TEXT"), ("documents", "first_by", "TEXT"), ("documents", "first_reason", "TEXT"),
           ("users", "areas", "TEXT DEFAULT '[]'"), ("users", "portal_id", "TEXT"), ("clients", "expires", "TEXT"))
# name -> (default, check). All options can only make releases stricter, never looser than the defaults.
OPTIONS = {
    "retention_days": (0, lambda v: _int(v, 0, 3650, "Retention")),
    "four_eyes": (False, lambda v: _bool(v)),
    "max_mb": (50, lambda v: _int(v, 1, 50, "File size in MB")),
    "types": (list(EXTENSIONS), lambda v: _types(v)),
    "terms": ([], lambda v: _terms(v)),
    "manual_areas": ([], lambda v: check_areas(v)),
}


class GatewayError(Exception):
    """Error the user can fix, with an HTTP code."""
    def __init__(self, code: int, text: str):
        super().__init__(text)
        self.code = code


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean(text: str) -> str:
    """Final clean-up before output: no control, direction or invisible characters."""
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    return "".join(c for c in text if c in "\n\t" or not (
        unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs", "Cn") or 0xFE00 <= ord(c) <= 0xFE0F or 0xE0100 <= ord(c) <= 0xE01EF
        or ord(c) in (0x115F, 0x1160, 0x3164, 0xFFA0)))


def public_name(name: str, doc: str) -> str:
    """The submitter chooses the file name. It may contain an instruction too."""
    plain = re.sub(r"[_\-.]+", " ", name)
    if len(name) > 120 or clean(name) != unicodedata.normalize("NFC", name) or "\n" in name or unicode_.scan(name, "") \
            or content.signals(name) or content.signals(plain) or content.markers(name):
        ext = Path(name).suffix.lower()
        return f"Document-{doc[:8]}{ext if re.fullmatch(r'[.][a-z]{3,4}', ext) else ''}"
    return name


class Store:
    def __init__(self, root: Path):
        self.vault = Vault(root)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(root / "gateway.db", check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript("PRAGMA journal_mode=WAL; PRAGMA secure_delete=ON;" + SCHEMA)
        for table, col, kind in COLUMNS:
            if col not in {c["name"] for c in self._all(f"PRAGMA table_info({table})")}:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
        self._db.execute("CREATE UNIQUE INDEX IF NOT EXISTS user_portal ON users(portal_id) WHERE portal_id IS NOT NULL")

    def close(self):
        with self._lock:
            self._db.close()

    def _all(self, sql, *args) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args)]

    def _one(self, sql, *args) -> dict | None:
        return next(iter(self._all(sql, *args)), None)

    def _tx(self):
        return _Transaction(self._lock, self._db)

    # ---- audit log ----
    def log(self, who: str, action: str, doc: str = "", detail: str = "") -> None:
        with self._tx():
            last = self._one("SELECT seq, seal FROM audit_log ORDER BY seq DESC LIMIT 1") or {"seq": 0, "seal": ""}
            row = [last["seq"] + 1, now(), who, action, doc, detail[:500]]
            self._db.execute("INSERT INTO audit_log VALUES(?,?,?,?,?,?,?)", (*row, self._seal(row, last["seal"])))

    def _seal(self, row, previous):
        return self.vault.seal(json.dumps([*row, previous], ensure_ascii=False).encode())

    def protocol(self, limit: int = 500, before: int | None = None, text: str = "") -> list[dict]:
        like = _like(text)
        return self._all("SELECT seq, time, who, action, document, detail FROM audit_log WHERE seq < ? AND (who LIKE ? ESCAPE '!' OR action LIKE ? "
                         "ESCAPE '!' OR document LIKE ? ESCAPE '!' OR detail LIKE ? ESCAPE '!') ORDER BY seq DESC LIMIT ?",
                         before or 1 << 60, like, like, like, like, limit)

    def protocol_intact(self) -> bool:
        previous, n = "", 0
        for r in self._all("SELECT * FROM audit_log ORDER BY seq"):
            n += 1
            row = [r[k] for k in ("seq", "time", "who", "action", "document", "detail")]
            if r["seq"] != n or not secrets.compare_digest(self._seal(row, previous), r["seal"]):
                return False
            previous = r["seal"]
        return True

    # ---- documents ----
    def add(self, data: bytes, name: str, area: str, source: str) -> str:
        check_area(area)
        doc = secrets.token_hex(16)
        name = name.replace("\\", "/").rsplit("/", 1)[-1][:200] or "Document"
        self.vault.write(ORIGINALS, doc, "original", data)
        with self._tx():
            self._db.execute("INSERT INTO documents(id,name,area,sha256,size,state,source,received) VALUES(?,?,?,?,?,?,?,?)",
                             (doc, name, area, hashlib.sha256(data).hexdigest(), len(data), WAITING, source, now()))
            self.log(source, "submitted", doc, f"Area {area}")
        return doc

    def get(self, doc: str) -> dict:
        d = self._one("SELECT * FROM documents WHERE id=?", doc)
        if not d:
            raise GatewayError(404, "Document not found")
        return d

    def list(self, states=(), area: str | None = None, limit: int = 500, offset: int = 0, source: str | None = None,
             doc: str | None = None, areas: list[str] | None = None, text: str = "", since: str = "", until: str = "") -> list[dict]:
        """areas: areas the user may access, empty or None means all. since and until are days (YYYY-MM-DD)."""
        where, args = ["1"], []
        if areas:
            where.append(f"area IN ({','.join('?' * len(areas))})")
            args += areas
        if text:
            where.append("(name LIKE ? ESCAPE '!' OR source LIKE ? ESCAPE '!' OR id LIKE ? ESCAPE '!' OR sha256 LIKE ? ESCAPE '!')")
            args += [_like(text)] * 4
        for op, day in ((">=", since), ("<=", until)):
            if day:
                where.append(f"substr(received,1,10) {op} ?")
                args.append(day)
        if states:
            where.append(f"state IN ({','.join('?' * len(states))})")
            args += states
        for col, v in (("area", area), ("source", source), ("id", doc)):
            if v is not None:
                where.append(f"{col}=?")
                args.append(v)
        return self._all(f"SELECT * FROM documents WHERE {' AND '.join(where)} ORDER BY received DESC, rowid DESC LIMIT ? OFFSET ?",
                         *args, limit, offset)

    def count(self, *states, areas: list[str] | None = None) -> int:
        extra = f" AND area IN ({','.join('?' * len(areas))})" if areas else ""
        return self._one(f"SELECT count(*) AS n FROM documents WHERE state IN ({','.join('?' * len(states))}){extra}", *states, *(areas or []))["n"]

    def twins(self, doc: str, areas: list[str] | None = None) -> list[dict]:
        """Other submissions with exactly the same content."""
        d = self.get(doc)
        same = self._all("SELECT id, name, area, state, received FROM documents WHERE sha256=? AND id<>? ORDER BY received DESC LIMIT 20", d["sha256"], doc)
        return [x for x in same if not areas or x["area"] in areas]

    def areas(self) -> list[str]:
        """All known areas from documents, clients, user rights and options."""
        found = {r["area"] for r in self._all("SELECT area FROM documents UNION SELECT area FROM clients")}
        for u in self._all("SELECT areas FROM users"):
            found |= set(json.loads(u["areas"] or "[]"))
        return sorted(found | set(self.option("manual_areas")) | {"General"}, key=str.lower)

    def stats(self, areas: list[str] | None = None, days: int = 30) -> dict:
        cond = f"area IN ({','.join('?' * len(areas))})" if areas else "1"
        args = list(areas or [])
        first = (datetime.now(timezone.utc) - timedelta(days=days - 1)).date()
        daily = {(first + timedelta(days=i)).isoformat(): {"clear": 0, "flagged": 0, "not_scannable": 0} for i in range(days)}
        for r in self._all(f"SELECT substr(received,1,10) AS day, status, count(*) AS n FROM documents WHERE {cond} AND status IS NOT NULL "
                           "AND received >= ? GROUP BY 1, 2", *args, first.isoformat()):
            kind = {"cleared": "clear", "note": "clear", "quarantine": "flagged"}.get(r["status"], "not_scannable")
            if r["day"] in daily:
                daily[r["day"]][kind] += r["n"]
        marks: dict[str, int] = {}
        for r in self._all(f"SELECT marks FROM documents WHERE {cond} AND marks IS NOT NULL AND received >= ?", *args, first.isoformat()):
            for m in json.loads(r["marks"]):
                marks[m] = marks.get(m, 0) + 1
        return {"states": {r["state"]: r["n"] for r in self._all(f"SELECT state, count(*) AS n FROM documents WHERE {cond} GROUP BY 1", *args)},
                "days": [{"day": k, **v} for k, v in daily.items()],
                "marks": sorted(({"name": k, "count": n} for k, n in marks.items()), key=lambda x: (-x["count"], x["name"]))[:8],
                "areas": self._all(f"SELECT area, count(*) AS count, sum(state='{HELD}') AS open FROM documents WHERE {cond} GROUP BY 1 ORDER BY 2 DESC LIMIT 12", *args),
                "oldest": self._one(f"SELECT min(received) AS t FROM documents WHERE {cond} AND state='{HELD}'", *args)["t"]}

    def history(self, doc: str) -> list[dict]:
        return self._all("SELECT time, who, action, detail FROM audit_log WHERE document=? ORDER BY seq DESC LIMIT 50", doc)

    def unfinished(self) -> list[str]:
        return [d["id"] for d in self._all("SELECT id FROM documents WHERE state IN (?,?) ORDER BY received", WAITING, RUNNING)]

    def start(self, doc: str) -> bool:
        with self._tx():
            return self._db.execute("UPDATE documents SET state=? WHERE id=? AND state IN (?,?)",
                                    (RUNNING, doc, WAITING, RUNNING)).rowcount == 1

    def finish(self, doc: str, rep: dict, html: str) -> str:
        """Take over the scan result. Only "Cleared" and "Cleared with note" pass without a person."""
        self.vault.write(ORIGINALS, doc, "report.json", json.dumps(rep, ensure_ascii=False).encode())
        self.vault.write(ORIGINALS, doc, "report.html", html.encode())
        text = clean(rep["visible_text"]).strip()
        ok = rep["status"] in ("cleared", "note") and not rep["errors"]
        d = self._one("SELECT name, area FROM documents WHERE id=?", doc) or {"name": "", "area": ""}
        # Custom rules hold back additional documents. They can never release anything the scan has blocked.
        label, notes = rep["label"], []
        terms = _found(self.option("terms"), d["name"] + "\n" + text)
        if terms:
            notes.append("Custom search term found: " + ", ".join(terms))
        if d["area"] in self.option("manual_areas"):
            notes.append(f"In the area {d['area']} a person always decides.")
        if ok and notes:
            ok, label = False, "Custom search term" if terms else "Manual release required"
        marks = sorted({f["technique"] for f in rep["findings"] if f.get("technique") and f["severity"] != "info"} | ({"Custom search term"} if terms else set()))
        state = RELEASED if ok else HELD
        complete = not rep["errors"] and not any(f["kind"] == "unverifiable" for f in rep["findings"])
        if ok:
            self.vault.write(OUTBOX, doc, "text", text.encode())
        with self._tx():
            n = self._db.execute(
                "UPDATE documents SET state=?, status=?, result=?, findings=?, complete=?, text_length=?, decided_by=?, decided_at=?, "
                "note=?, marks=? WHERE id=? AND state=?", (state, rep["status"], label, sum(f["severity"] != "info" for f in rep["findings"]),
                                             complete, len(text), "Automatic" if ok else None, now() if ok else None,
                                             " ".join(notes), json.dumps(marks, ensure_ascii=False), doc, RUNNING)).rowcount
            if n:
                self.log("Automatic", "released" if ok else "quarantined", doc, " · ".join([label, *notes]))
        if not n:
            self.vault.remove(OUTBOX, doc)
            self.vault.remove(ORIGINALS, doc)  # the document was deleted during the scan
        return state

    def decide(self, doc: str, action: str, reason: str, who: str) -> str:
        """Returns the new state. With four-eyes release the document stays blocked after the first approval."""
        reason = " ".join(reason.split())
        if len(reason) < 10:
            raise GatewayError(422, "Please give a reason of at least 10 characters.")
        moves = {"release": ((HELD, REJECTED), RELEASED), "reject": ((HELD,), REJECTED), "withdraw": ((RELEASED,), HELD)}
        if action not in moves:
            raise GatewayError(422, "Unknown decision")
        old, new = moves[action]
        if new == RELEASED:
            text = self.preview(doc)
            if not text:
                raise GatewayError(409, "There is no scanned text that could be released. Please request a readable version.")
            if self.option("four_eyes"):
                with self._tx():
                    if self._db.execute("UPDATE documents SET first_by=?, first_reason=? WHERE id=? AND first_by IS NULL AND state IN (?,?)",
                                        (who, reason[:1000], doc, *old)).rowcount:
                        self.log(who, "first approval", doc, reason)
                        return self.get(doc)["state"]
                    if self.get(doc)["first_by"] == who:
                        raise GatewayError(409, "Four-eyes release: a second person has to approve.")
            self.vault.write(OUTBOX, doc, "text", text.encode())
        with self._tx():
            done = self._db.execute(f"UPDATE documents SET state=?, decided_by=?, decided_at=?, reason=?, first_by=NULL, first_reason=NULL "
                                    f"WHERE id=? AND state IN "
                                    f"({','.join('?' * len(old))})", (new, who, now(), reason[:1000], doc, *old)).rowcount
            if done:
                self.log(who, {"release": "released", "reject": "rejected", "withdraw": "release withdrawn"}[action], doc, reason)
        if self.get(doc)["state"] != RELEASED:
            self.vault.remove(OUTBOX, doc)
        if not done:
            raise GatewayError(409, "The state of the document has changed in the meantime. Please reload.")
        return new

    def recheck(self, doc: str, who: str) -> None:
        """Scan again with the current rules. Nothing is released until the result is in."""
        with self._tx():
            if not self._db.execute("UPDATE documents SET state=?, status=NULL, result=NULL, decided_by=NULL, decided_at=NULL, "
                                    "reason=NULL, first_by=NULL, first_reason=NULL, note=NULL, marks=NULL WHERE id=? AND state IN (?,?,?)", (WAITING, doc, HELD, RELEASED, REJECTED)).rowcount:
                raise GatewayError(409, "The document is being scanned right now.")
            self.log(who, "scanned again", doc)
        self.vault.remove(OUTBOX, doc)

    def preview(self, doc: str) -> str:
        """The text an AI would receive after the release."""
        self.get(doc)
        raw = self.vault.read(ORIGINALS, doc, "report.json")
        return clean(json.loads(raw)["visible_text"]).strip() if raw else ""

    def released_text(self, doc: str) -> str:
        if self.get(doc)["state"] != RELEASED:
            raise GatewayError(409, "Document is not released")
        raw = self.vault.read(OUTBOX, doc, "text")
        if raw is None:
            raise GatewayError(409, "Document is not released")
        return raw.decode()

    def delete(self, doc: str, who: str, why: str = "") -> None:
        d = self.get(doc)
        with self._tx():
            self._db.execute("DELETE FROM documents WHERE id=?", (doc,))
            self.log(who, "deleted", doc, why or f"SHA-256 {d['sha256']}")
        self.vault.remove(OUTBOX, doc)
        self.vault.remove(ORIGINALS, doc)

    def expire(self) -> int:
        days = self.option("retention_days")
        if not days:
            return 0
        limit = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        old = self._all("SELECT id FROM documents WHERE state IN (?,?) AND decided_at < ?", RELEASED, REJECTED, limit)
        for d in old:
            self.delete(d["id"], "Automatic", f"Retention period of {days} days expired")
        return len(old)

    # ---- settings ----
    def setting(self, name: str, default):
        r = self._one("SELECT value FROM settings WHERE name=?", name)
        return json.loads(r["value"]) if r else default

    def option(self, name: str):
        return self.setting(name, OPTIONS[name][0])

    def options(self) -> dict:
        return {k: self.option(k) for k in OPTIONS}

    def set_options(self, values: dict, who: str) -> None:
        if not values or not set(values) <= set(OPTIONS):
            raise GatewayError(422, "Unknown option")
        checked = {k: OPTIONS[k][1](v) for k, v in values.items()}
        with self._tx():
            for k, v in checked.items():
                old = self.option(k)
                if old != v:
                    self._db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, json.dumps(v, ensure_ascii=False)))
                    self.log(who, "option changed", "", f"{k}: {json.dumps(old, ensure_ascii=False)} -> {json.dumps(v, ensure_ascii=False)}")

    def set_retention(self, days: int, who: str) -> None:
        self.set_options({"retention_days": days}, who)

    # ---- users ----
    def has_users(self) -> bool:
        return self._one("SELECT 1 AS x FROM users LIMIT 1") is not None

    def users(self) -> list[dict]:
        out = self._all("SELECT id, name, role, active, areas, portal_id IS NOT NULL AS portal FROM users ORDER BY name")
        return [{**u, "areas": json.loads(u["areas"] or "[]"), "portal": bool(u["portal"])} for u in out]

    def _user(self, uid: int) -> dict:
        u = self._one("SELECT * FROM users WHERE id=?", uid)
        if not u:
            raise GatewayError(404, "User not found")
        return u

    def _keep_admin(self, u: dict) -> None:
        if u["role"] == "admin" and u["active"] and self._one("SELECT count(*) AS n FROM users WHERE role='admin' AND active=1")["n"] < 2:
            raise GatewayError(409, "The last administrator cannot be locked or downgraded.")

    def portal_user(self, pid: str, name: str, role: str) -> dict | None:
        """A person signed in by the portal. The portal alone sets the role, the gateway sets areas and locks."""
        u = self._one("SELECT * FROM users WHERE portal_id=?", pid)
        if not u:
            base = re.sub(r"[^\w .@\-]", "", name).strip()[:48]
            base = base if len(base) > 1 and base.lower() != "automatic" else "Portal account"
            with self._tx():
                u = self._one("SELECT * FROM users WHERE portal_id=?", pid)
                if not u:
                    free, n = base, 1
                    while self._one("SELECT 1 AS x FROM users WHERE name=?", free):
                        n += 1
                        free = f"{base} {n}"
                    self._db.execute("INSERT INTO users(name,password,role,active,portal_id) VALUES(?,'',?,1,?)", (free, role, pid))
                    self.log(free, "user created", "", f"via the portal ({role})")
                    u = self._one("SELECT * FROM users WHERE portal_id=?", pid)
        if u["role"] != role:
            with self._tx():
                self._db.execute("UPDATE users SET role=? WHERE id=?", (role, u["id"]))
                self.log("Portal", "role changed", "", f"{u['name']}: {u['role']} -> {role}")
        if not u["active"]:
            return None
        return {"id": u["id"], "name": u["name"], "role": role, "areas": json.loads(u["areas"] or "[]"), "portal": True,
                "csrf": self.vault.seal(f"csrf/{pid}".encode())}

    def set_user(self, uid: int, role: str, areas: list[str], who: str) -> None:
        areas = check_areas(areas)
        if role not in ROLES:
            raise GatewayError(422, "Unknown role")
        with self._tx():
            u = self._user(uid)
            if u["portal_id"] and role != u["role"]:
                raise GatewayError(409, "The role of this account is assigned in the portal.")
            if role != "admin":
                self._keep_admin(u)
            self._db.execute("UPDATE users SET role=?, areas=? WHERE id=?", (role, json.dumps(areas, ensure_ascii=False), uid))
            self.log(who, "user changed", "", f"{u['name']} ({role}, areas: {', '.join(areas) or 'all'})")

    def reset_password(self, uid: int, password: str, who: str) -> None:
        if self._user(uid)["portal_id"]:
            raise GatewayError(409, "This account signs in through the portal and has no password here.")
        self.set_password(uid, password, who)

    def add_user(self, name: str, password: str, role: str, who: str, first: bool = False, areas: list[str] | None = None) -> None:
        areas = check_areas(areas or [])
        name = name.strip()
        if not re.fullmatch(r"[\w .@\-]{2,60}", name) or name.lower() == "automatic":
            raise GatewayError(422, "Name: 2 to 60 letters, digits, spaces, full stops, @ or hyphens.")
        if role not in ROLES:
            raise GatewayError(422, "Unknown role")
        stored = _hash(password)
        with self._tx():
            if first and self.has_users():
                raise GatewayError(409, "Setup has already been completed.")
            try:
                self._db.execute("INSERT INTO users(name,password,role,active,areas) VALUES(?,?,?,1,?)",
                                 (name, stored, role, json.dumps(areas, ensure_ascii=False)))
            except sqlite3.IntegrityError as e:
                raise GatewayError(409, "This name already exists.") from e
            self.log(who or name, "user created", "", f"{name} ({role})")

    def set_password(self, uid: int, password: str, who: str) -> None:
        stored = _hash(password)
        with self._tx():
            self._db.execute("UPDATE users SET password=? WHERE id=?", (stored, uid))
            self._db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            self.log(who, "password changed", "", f"User {uid}")

    def set_active(self, uid: int, active: bool, who: str) -> None:
        with self._tx():
            u = self._user(uid)
            if not active:
                self._keep_admin(u)
            self._db.execute("UPDATE users SET active=? WHERE id=?", (int(active), uid))
            self._db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            self.log(who, "user unlocked" if active else "user locked", "", u["name"])

    def check_password(self, name: str, password: str) -> dict | None:
        u = self._one("SELECT * FROM users WHERE name=?", name.strip())
        good = _verify(password, u and u["password"] or _DUMMY)  # takes the same time whether the name exists or not
        return u if u and u["password"] and good and u["active"] else None

    def login(self, name: str, password: str) -> tuple[str, str] | None:
        u = self.check_password(name, password)
        if not u:
            return None
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with self._tx():
            self._db.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
            self._db.execute("INSERT INTO sessions VALUES(?,?,?,?)", (digest(token), u["id"], csrf, time.time() + SESSION_HOURS * 3600))
            self.log(u["name"], "signed in")
        return token, csrf

    def session(self, token: str) -> dict | None:
        u = self._one("SELECT b.id, b.name, b.role, b.areas, s.csrf FROM sessions s JOIN users b ON b.id=s.user_id "
                         "WHERE s.token=? AND s.expires > ? AND b.active=1", digest(token), time.time()) if token else None
        return u and {**u, "areas": json.loads(u["areas"] or "[]"), "portal": False}

    def logout(self, token: str) -> None:
        with self._tx():
            self._db.execute("DELETE FROM sessions WHERE token=?", (digest(token),))

    # ---- access for programs and AI ----
    def clients(self) -> list[dict]:
        return self._all("SELECT id, name, permission, area, active, created, last_used, expires FROM clients ORDER BY active DESC, name")

    def add_client(self, name: str, right: str, area: str, who: str, days: int = 0) -> str:
        check_area(area)
        if right not in ("submit", "read"):
            raise GatewayError(422, "Unknown permission")
        if not re.fullmatch(r"[\w .\-]{2,60}", name.strip()):
            raise GatewayError(422, "Name: 2 to 60 letters, digits, spaces, full stops or hyphens.")
        _int(days, 0, 3650, "Validity in days")
        ends = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds") if days else None
        token = "dg_" + secrets.token_urlsafe(32)
        with self._tx():
            self._db.execute("INSERT INTO clients(name,token,permission,area,active,created,expires) VALUES(?,?,?,?,1,?,?)",
                             (name.strip(), digest(token), right, area, now(), ends))
            self.log(who, "access created", "", f"{name.strip()} ({right}, area {area}{f', valid for {days} days' if days else ''})")
        return token

    def revoke_client(self, cid: int, who: str) -> None:
        with self._tx():
            if not self._db.execute("UPDATE clients SET active=0 WHERE id=? AND active=1", (cid,)).rowcount:
                raise GatewayError(404, "Access not found or already revoked")
            self.log(who, "access revoked", "", f"No. {cid}")

    def client(self, token: str) -> dict | None:
        c = self._one("SELECT id, name, permission, area FROM clients WHERE token=? AND active=1 AND (expires IS NULL OR expires > ?)", digest(token), now())
        if c:
            with self._tx():
                self._db.execute("UPDATE clients SET last_used=? WHERE id=?", (now(), c["id"]))
        return c


class _Transaction:
    """Can be nested: only the outermost level commits."""
    def __init__(self, lock, db):
        self.lock, self.db = lock, db

    def __enter__(self):
        self.lock.acquire()
        self.outer = not self.db.in_transaction
        if self.outer:
            self.db.execute("BEGIN IMMEDIATE")

    def __exit__(self, kind, *_):
        try:
            if self.outer:
                self.db.execute("ROLLBACK" if kind else "COMMIT")
        finally:
            self.lock.release()


def check_area(area: str) -> None:
    if not AREA.fullmatch(area) or content.signals(area):
        raise GatewayError(422, "Area: 1 to 60 letters, digits, spaces, full stops or hyphens.")


def check_areas(areas) -> list[str]:
    if not isinstance(areas, list) or len(areas) > 50 or not all(isinstance(a, str) for a in areas):
        raise GatewayError(422, "Please enter at most 50 areas.")
    out = sorted({a.strip() for a in areas if a.strip()}, key=str.lower)
    for a in out:
        check_area(a)
    return out


def _int(v, low, high, what):
    if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
        raise GatewayError(422, f"{what}: please enter {low} to {high}.")
    return v


def _bool(v):
    if not isinstance(v, bool):
        raise GatewayError(422, "Please choose yes or no.")
    return v


def _types(v):
    if not isinstance(v, list) or not v or not set(map(str, v)) <= set(EXTENSIONS):
        raise GatewayError(422, "Please choose at least one supported file type.")
    return [e for e in EXTENSIONS if e in v]


def _fold(text):
    return " ".join(unicode_.normalize(text).casefold().split())


def _terms(v):
    if not isinstance(v, list) or len(v) > 200 or not all(isinstance(t, str) for t in v):
        raise GatewayError(422, "Please enter at most 200 search terms.")
    out = list(dict.fromkeys(" ".join(t.split()) for t in v if t.strip()))
    if any(not 3 <= len(_fold(t)) <= 100 for t in out):
        raise GatewayError(422, "Search terms need 3 to 100 characters.")
    return out


def _found(terms, text):
    """Fixed text comparison, ignoring case. No patterns, so that no input can slow down the scan."""
    folded = _fold(text) if terms else ""
    return [t for t in terms if _fold(t) in folded]


def _like(text):
    return "%" + re.sub(r"([!%_])", r"!\1", text.strip()[:100]) + "%"


def _hash(password: str) -> str:
    if not 12 <= len(password) <= 200:
        raise GatewayError(422, "The password needs at least 12 characters.")
    salt = secrets.token_bytes(16)
    return salt.hex() + ":" + _scrypt(password, salt).hex()


def _scrypt(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=1 << 15, r=8, p=1, maxmem=1 << 26)


def _verify(password, stored):
    salt, want = stored.split(":")
    return secrets.compare_digest(_scrypt(password[:200], bytes.fromhex(salt)).hex(), want)


_DUMMY = "00" * 16 + ":" + "00" * 64
