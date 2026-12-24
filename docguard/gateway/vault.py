"""Encrypted file store. It keeps search tools or AI assistants on the same computer from reading along casually."""
from __future__ import annotations

import hashlib
import hmac
import os
import sys
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class Vault:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        f = root / "key.dat"
        if f.exists():
            key = _unprotect(f.read_bytes())
        else:
            if (root / "gateway.db").exists():
                raise SystemExit(f"Key file is missing: {f}. Please restore it from the backup.")
            key = AESGCM.generate_key(256)
            f.write_bytes(_protect(key))
            if sys.platform != "win32":
                f.chmod(0o600)
        self._aes = AESGCM(key)
        self._mac = hashlib.sha256(b"audit_log" + key).digest()

    def write(self, area: str, doc: str, name: str, data: bytes) -> None:
        d = self.root / area / doc
        d.mkdir(parents=True, exist_ok=True)
        nonce = os.urandom(12)
        tmp = d / (name + ".new")
        tmp.write_bytes(nonce + self._aes.encrypt(nonce, data, f"{area}/{doc}/{name}".encode()))
        tmp.replace(d / name)

    def read(self, area: str, doc: str, name: str) -> bytes | None:
        try:
            raw = (self.root / area / doc / name).read_bytes()
        except FileNotFoundError:
            return None
        try:
            # The location is authenticated too: swapped files are noticed.
            return self._aes.decrypt(raw[:12], raw[12:], f"{area}/{doc}/{name}".encode())
        except (InvalidTag, ValueError) as e:
            raise OSError("File in the store is damaged or was changed") from e

    def remove(self, area: str, doc: str) -> None:
        d = self.root / area / doc
        if d.is_dir():
            for f in d.iterdir():
                f.unlink()
            d.rmdir()

    def seal(self, data: bytes) -> str:
        return hmac.new(self._mac, data, hashlib.sha256).hexdigest()


def _protect(key: bytes) -> bytes:
    if sys.platform != "win32":
        return key
    import win32crypt
    return win32crypt.CryptProtectData(key, "doc-guard", None, None, None, 1)


def _unprotect(raw: bytes) -> bytes:
    if sys.platform != "win32":
        return raw
    import pywintypes
    import win32crypt
    try:
        return win32crypt.CryptUnprotectData(raw, None, None, None, 1)[1]
    except pywintypes.error as e:
        raise SystemExit("The store belongs to another Windows account or the key is damaged.") from e
