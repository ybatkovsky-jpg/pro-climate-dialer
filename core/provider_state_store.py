"""Durable, transactional voice-provider reservation state.

Use a dedicated local SQLite file shared by all selector instances on one host.
Initialization is explicit; subsequent operations never create a missing file.
No phone numbers, transcripts or credentials are stored.
"""
import sqlite3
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

    @contextmanager
    def transaction(self):
        uri = self.path.as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            active = db.execute(
                "SELECT session_id,profile_id,revision FROM voice_reservation WHERE id=1"
            ).fetchone()
            blocked = {row[0] for row in db.execute("SELECT profile_id FROM voice_quarantine")}
            state = SelectionState(active=active, blocked=blocked.copy())
            yield state
            if state.active != active:
                db.execute("DELETE FROM voice_reservation WHERE id=1")
                if state.active is not None:
                    db.execute("INSERT INTO voice_reservation VALUES (1,?,?,?)", state.active)
            for profile in state.blocked - blocked:
                db.execute("INSERT INTO voice_quarantine VALUES (?)", (profile,))
            for profile in blocked - state.blocked:
                db.execute("DELETE FROM voice_quarantine WHERE profile_id=?", (profile,))
