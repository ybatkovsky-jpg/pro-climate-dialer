"""Durable, transactional voice-provider reservation state.

Use a dedicated local SQLite file shared by all selector instances on one host.
Initialization is explicit; subsequent operations never create a missing file.
Reservation tables do not contain personal data. Staging sales tables contain
only authorized test contact data; keep this file in a private directory.
"""
import sqlite3
import json
import re
import os
import time
from uuid import UUID
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class SelectionState:
    active: tuple[str, str, str] | None = None  # session, profile, revision
    blocked: set[str] = field(default_factory=set)


class ProviderStateStore:
    def __init__(self, path):
        self.path = Path(path).resolve()

    def initialize(self):
        """Explicit first-time initialization; never resets existing state."""
        # Create with restrictive permissions before SQLite opens the file.
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS voice_reservation (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    session_id TEXT NOT NULL CHECK(length(session_id)>0),
                    profile_id TEXT NOT NULL CHECK(length(profile_id)>0),
                    revision TEXT NOT NULL CHECK(length(revision)>0)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS voice_quarantine (
                    profile_id TEXT PRIMARY KEY NOT NULL CHECK(length(profile_id)>0)
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS staging_sales_result (
                    session_uuid TEXT PRIMARY KEY,
                    phone TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at INTEGER NOT NULL,
                    terminal_confirmed INTEGER NOT NULL DEFAULT 0
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS staging_do_not_contact (
                    phone TEXT PRIMARY KEY,
                    session_uuid TEXT NOT NULL,
                    requested_at INTEGER NOT NULL
                )
            """)

    @staticmethod
    def normalize_phone(phone):
        if not isinstance(phone, str) or not re.fullmatch(r"\+?[0-9]{10,15}", phone):
            raise ValueError("invalid phone")
        digits = phone.lstrip("+")
        if len(digits) == 10:
            digits = "7" + digits
        elif len(digits) == 11 and digits.startswith("8"):
            digits = "7" + digits[1:]
        return "+" + digits

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=rw", uri=True, timeout=1)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def assert_contact_allowed(self, phone):
        phone = self.normalize_phone(phone)
        with self._db() as db:
            if db.execute("SELECT 1 FROM staging_do_not_contact WHERE phone=?", (phone,)).fetchone():
                raise RuntimeError("contact suppressed")

    def save_sales_snapshot(self, session_uuid, phone, payload):
        """Persist per-turn state only for the currently owned reservation.
        Opt-out is sticky and atomically saved with the snapshot.
        """
        session_uuid = str(UUID(session_uuid))
        phone = self.normalize_phone(phone)
        if not isinstance(payload, dict) or type(payload.get("opt_out_requested")) is not bool:
            raise ValueError("invalid sales snapshot")
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True)
        if len(encoded.encode("utf-8")) > 16384:
            raise ValueError("sales snapshot too large")
        now = int(time.time())
        with self._db() as db:
            owned = db.execute("SELECT session_id FROM voice_reservation WHERE id=1").fetchone()
            if owned != (session_uuid,):
                raise RuntimeError("sales session not reserved")
            existing = db.execute("SELECT phone,terminal_confirmed,payload FROM staging_sales_result WHERE session_uuid=?",
                                  (session_uuid,)).fetchone()
            if existing and (existing[0] != phone or existing[1] or
                             (json.loads(existing[2]).get("opt_out_requested") and not payload["opt_out_requested"])):
                raise RuntimeError("invalid sales state transition")
            db.execute("""INSERT INTO staging_sales_result VALUES (?,?,?,?,0)
                ON CONFLICT(session_uuid) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at""",
                (session_uuid, phone, encoded, now))
            if payload["opt_out_requested"]:
                db.execute("INSERT OR IGNORE INTO staging_do_not_contact VALUES (?,?,?)",
                           (phone, session_uuid, now))

    def sales_result(self, session_uuid):
        with self._db() as db:
            row = db.execute("SELECT payload,terminal_confirmed FROM staging_sales_result WHERE session_uuid=?",
                             (str(UUID(session_uuid)),)).fetchone()
            if row is None:
                return None
            return {"snapshot": json.loads(row[0]), "terminal_confirmed": bool(row[1])}


    @contextmanager
    def transaction(self, *, contact_phone=None):
        uri = self.path.as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            if contact_phone is not None:
                phone = self.normalize_phone(contact_phone)
                if db.execute("SELECT 1 FROM staging_do_not_contact WHERE phone=?", (phone,)).fetchone():
                    raise RuntimeError("contact suppressed")
            active = db.execute(
                "SELECT session_id,profile_id,revision FROM voice_reservation WHERE id=1"
            ).fetchone()
            blocked = {row[0] for row in db.execute("SELECT profile_id FROM voice_quarantine")}
            state = SelectionState(active=active, blocked=blocked.copy())
            yield state
            if state.active != active:
                if active is not None and state.active is None:
                    db.execute("UPDATE staging_sales_result SET terminal_confirmed=1 WHERE session_uuid=?", (active[0],))
                db.execute("DELETE FROM voice_reservation WHERE id=1")
                if state.active is not None:
                    db.execute("INSERT INTO voice_reservation VALUES (1,?,?,?)", state.active)
            for profile in state.blocked - blocked:
                db.execute("INSERT INTO voice_quarantine VALUES (?)", (profile,))
            for profile in blocked - state.blocked:
                db.execute("DELETE FROM voice_quarantine WHERE profile_id=?", (profile,))
