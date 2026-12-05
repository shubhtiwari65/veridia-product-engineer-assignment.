"""Requests, revisions and capacity holds, kept in SQLite.

Why this exists: several buyers use the tool at once, and some change their
requirement partway through.

* A change never edits a request in place. It adds a new revision, and the
  revision stores its own as_of date, so any past answer can be replayed
  exactly.
* A buyer can place a short hold on a supplier's capacity. Holds are written
  inside a write-locked transaction (BEGIN IMMEDIATE), so two buyers racing
  for the last capacity cannot both succeed.
* A new revision releases the holds of the old one: the old requirement no
  longer exists, so neither should its claims on capacity.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "var" / "veridia.db"
HOLD_HOURS = 48

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    payload TEXT NOT NULL,          -- normalised requirement, including as_of
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    PRIMARY KEY (id, revision)
);
CREATE TABLE IF NOT EXISTS holds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    supplier_uid TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    released_at TEXT,
    release_reason TEXT
);
CREATE INDEX IF NOT EXISTS holds_supplier ON holds (supplier_uid, released_at, expires_at);
"""


class NotFound(Exception):
    pass


class HoldConflict(Exception):
    def __init__(self, supplier_uid: str, held: int, capacity: int, wanted: int):
        self.supplier_uid, self.held, self.capacity, self.wanted = supplier_uid, held, capacity, wanted
        super().__init__(
            f"{supplier_uid}: {held:,} of {capacity:,} units/month already held by other buyers; "
            f"cannot hold {wanted:,} more")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str | Path = DEFAULT_DB):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._db() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        if self.path != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @contextmanager
    def _db(self):
        """Autocommit connection that is always closed."""
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    # ---- requests -------------------------------------------------------

    def create_request(self, normalised: dict) -> dict:
        rid = "REQ-" + uuid.uuid4().hex[:8].upper()
        with self._db() as conn:
            conn.execute("INSERT INTO requests (id, revision, payload, created_at) VALUES (?, 1, ?, ?)",
                         (rid, json.dumps(normalised, sort_keys=True), _iso(_now())))
        return self.get_request(rid)

    def revise_request(self, rid: str, normalised: dict) -> dict:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT MAX(revision) r, status FROM requests WHERE id = ?",
                               (rid,)).fetchone()
            if row is None or row["r"] is None:
                raise NotFound(rid)
            if row["status"] != "open":
                raise ValueError(f"{rid} is closed")
            new_rev = row["r"] + 1
            conn.execute("INSERT INTO requests (id, revision, payload, created_at) VALUES (?, ?, ?, ?)",
                         (rid, new_rev, json.dumps(normalised, sort_keys=True), _iso(_now())))
            conn.execute("UPDATE holds SET released_at = ?, release_reason = ? "
                         "WHERE request_id = ? AND revision < ? AND released_at IS NULL",
                         (_iso(_now()), f"requirement changed (revision {new_rev})", rid, new_rev))
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return self.get_request(rid)

    def get_request(self, rid: str, revision: int | None = None) -> dict:
        with self._db() as conn:
            if revision is None:
                row = conn.execute("SELECT * FROM requests WHERE id = ? ORDER BY revision DESC LIMIT 1",
                                   (rid,)).fetchone()
            else:
                row = conn.execute("SELECT * FROM requests WHERE id = ? AND revision = ?",
                                   (rid, revision)).fetchone()
            if row is None:
                raise NotFound(rid)
            revisions = conn.execute("SELECT COUNT(*) FROM requests WHERE id = ?", (rid,)).fetchone()[0]
        return {"id": row["id"], "revision": row["revision"], "latest_revision": revisions,
                "status": row["status"], "created_at": row["created_at"],
                "requirement": json.loads(row["payload"])}

    def close_request(self, rid: str) -> None:
        self.get_request(rid)
        with self._db() as conn:
            conn.execute("UPDATE requests SET status = 'closed' WHERE id = ?", (rid,))
            conn.execute("UPDATE holds SET released_at = ?, release_reason = 'request closed' "
                         "WHERE request_id = ? AND released_at IS NULL", (_iso(_now()), rid))

    def open_requests(self) -> list[dict]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT r.* FROM requests r JOIN (SELECT id, MAX(revision) m FROM requests GROUP BY id) l "
                "ON r.id = l.id AND r.revision = l.m WHERE r.status = 'open' ORDER BY r.id").fetchall()
        return [{"id": r["id"], "revision": r["revision"], "requirement": json.loads(r["payload"])}
                for r in rows]

    # ---- holds ----------------------------------------------------------

    def place_hold(self, rid: str, supplier_uid: str, quantity: int, capacity: int,
                   now: datetime | None = None, hours: int = HOLD_HOURS) -> dict:
        now = now or _now()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")   # one writer at a time: no double-booking
            req = conn.execute("SELECT MAX(revision) r, status FROM requests WHERE id = ?",
                               (rid,)).fetchone()
            if req is None or req["r"] is None:
                raise NotFound(rid)
            if req["status"] != "open":
                raise ValueError(f"{rid} is closed")
            existing = conn.execute(
                "SELECT * FROM holds WHERE request_id = ? AND revision = ? AND supplier_uid = ? "
                "AND released_at IS NULL AND expires_at > ?",
                (rid, req["r"], supplier_uid, _iso(now))).fetchone()
            if existing:                      # idempotent: asking twice is fine
                conn.execute("COMMIT")
                return dict(existing)
            held = conn.execute(
                "SELECT COALESCE(SUM(quantity), 0) FROM holds WHERE supplier_uid = ? "
                "AND request_id != ? AND released_at IS NULL AND expires_at > ?",
                (supplier_uid, rid, _iso(now))).fetchone()[0]
            if held + quantity > capacity:
                raise HoldConflict(supplier_uid, held, capacity, quantity)
            cur = conn.execute(
                "INSERT INTO holds (request_id, revision, supplier_uid, quantity, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (rid, req["r"], supplier_uid, quantity, _iso(now), _iso(now + timedelta(hours=hours))))
            hold = dict(conn.execute("SELECT * FROM holds WHERE id = ?", (cur.lastrowid,)).fetchone())
            conn.execute("COMMIT")
            return hold
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def release_hold(self, hold_id: int, reason: str = "released by buyer") -> dict:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM holds WHERE id = ?", (hold_id,)).fetchone()
            if row is None:
                raise NotFound(f"hold {hold_id}")
            if row["released_at"] is None:
                conn.execute("UPDATE holds SET released_at = ?, release_reason = ? WHERE id = ?",
                             (_iso(_now()), reason, hold_id))
                row = conn.execute("SELECT * FROM holds WHERE id = ?", (hold_id,)).fetchone()
        return dict(row)

    def holds_for(self, rid: str) -> list[dict]:
        with self._db() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM holds WHERE request_id = ? ORDER BY id", (rid,)).fetchall()]

    def held_elsewhere(self, rid: str | None, now: datetime | None = None) -> dict[str, int]:
        now = now or _now()
        with self._db() as conn:
            rows = conn.execute(
                "SELECT supplier_uid, SUM(quantity) q FROM holds WHERE released_at IS NULL "
                "AND expires_at > ? AND request_id != ? GROUP BY supplier_uid",
                (_iso(now), rid or "")).fetchall()
        return {r["supplier_uid"]: r["q"] for r in rows}
