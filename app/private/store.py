"""Single-owner, encrypted SQLite storage shared by the web and MCP processes."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


class StorageError(RuntimeError):
    pass


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


class Store:
    def __init__(self, path: str | Path, key: str | bytes):
        self.path = Path(path)
        try:
            self.cipher = Fernet(key.encode() if isinstance(key, str) else key)
        except (ValueError, TypeError) as exc:
            raise StorageError("Invalid meal-planner encryption key") from exc
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Prevent creation of a world-readable database even on a hostile umask.
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        with self.connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL CHECK(kind IN ('plan','log')),
                    day TEXT NOT NULL,
                    request_key TEXT,
                    sealed BLOB NOT NULL,
                    UNIQUE(kind, request_key)
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS by_kind_day ON records(kind, day)")
            db.execute("CREATE TABLE IF NOT EXISTS key_check (sealed BLOB NOT NULL)")
            db.execute("BEGIN IMMEDIATE")
            check = db.execute("SELECT sealed FROM key_check LIMIT 1").fetchone()
            if check is None:
                db.execute("INSERT INTO key_check VALUES (?)", (self.cipher.encrypt(b"heb-private-v1"),))
            else:
                try:
                    if self.cipher.decrypt(check[0]) != b"heb-private-v1":
                        raise InvalidToken()
                except InvalidToken as exc:
                    raise StorageError("Wrong meal-planner encryption key; refusing to open database") from exc
            db.commit()

    @classmethod
    def from_env(cls):
        key = os.environ.get("MEAL_DATA_KEY")
        if not key:
            raise StorageError("MEAL_DATA_KEY is required; no plaintext fallback")
        return cls(os.environ.get("MEAL_DB_PATH", "private-data/meals.db"), key)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    def _open(self, row) -> dict:
        try:
            envelope = json.loads(self.cipher.decrypt(row["sealed"]))
        except (InvalidToken, ValueError) as exc:
            raise StorageError("Encrypted record could not be verified") from exc
        if (envelope["id"], envelope["kind"], envelope["day"]) != (row["id"], row["kind"], row["day"]):
            raise StorageError("Record integrity check failed")
        return {"id": row["id"], **envelope["payload"]}

    def add(self, kind: str, day: str, payload: dict, request_key: str | None = None, request_data=None) -> dict:
        # Keep the request digest inside the authenticated encrypted envelope.
        fingerprint = hashlib.sha256(canonical(request_data if request_data is not None else payload)).hexdigest()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if request_key:
                row = db.execute("SELECT * FROM records WHERE kind=? AND request_key=?", (kind, request_key)).fetchone()
                if row:
                    result = self._open(row)
                    envelope = json.loads(self.cipher.decrypt(row["sealed"]))
                    if envelope["fingerprint"] != fingerprint:
                        raise StorageError("Request ID already used for different meal data")
                    db.commit()
                    return result
            cur = db.execute(
                "INSERT INTO records(kind,day,request_key,sealed) VALUES (?,?,?,?)",
                (kind, day, request_key, b""),
            )
            rid = cur.lastrowid
            sealed = self.cipher.encrypt(canonical({"id": rid, "kind": kind, "day": day,
                                                    "fingerprint": fingerprint, "payload": payload}))
            db.execute("UPDATE records SET sealed=? WHERE id=?", (sealed, rid))
            db.commit()
            return {"id": rid, **payload}

    def get(self, kind: str, rid: int) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM records WHERE kind=? AND id=?", (kind, rid)).fetchone()
            return self._open(row) if row else None

    def list(self, kind: str, start: str | None = None, end: str | None = None, limit: int = 10000) -> list[dict]:
        where, params = ["kind=?"], [kind]
        if start:
            where.append("day>=?")
            params.append(start)
        if end:
            where.append("day<=?")
            params.append(end)
        order = "day DESC,id DESC" if kind == "plan" else "day,id"
        with self.connect() as db:
            rows = db.execute(f"SELECT * FROM records WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?", (*params, limit))
            return [self._open(r) for r in rows]

    def delete_log(self, rid: int) -> bool:
        with self.connect() as db:
            return db.execute("DELETE FROM records WHERE kind='log' AND id=?", (rid,)).rowcount == 1
