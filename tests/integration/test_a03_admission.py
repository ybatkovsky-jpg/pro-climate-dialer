"""SQLite admission atomicity and old-slot migration."""
import sqlite3
from uuid import uuid4

import pytest

from middleware import outbound_session
from middleware.database import get_connection
from core.voice_budget import VoiceBudget


def test_a03_claim_rolls_back_budget_if_slot_insert_fails(isolated_repos):
    budget = VoiceBudget(isolated_repos.path)
    budget.configure_period("approved", 10000000)
    with get_connection() as db, db:
        db.execute("""CREATE TRIGGER fail_slot BEFORE INSERT ON outbound_session
            BEGIN SELECT RAISE(ABORT, 'simulated storage error'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        outbound_session.claim(str(uuid4()), phone="79000000001", scenario="cold_call",
                               budget_hold=("approved", "v1", 5000000))
    assert outbound_session.current() is None
    assert budget.summary("approved")["reserved_micro"] == 0


def test_a03_old_slot_migration(tmp_path, monkeypatch):
    from contextlib import closing
    from middleware import database
    from middleware.models import init_db
    path = str(tmp_path / "old.sqlite")
    uid = str(uuid4())
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE outbound_session(slot INTEGER PRIMARY KEY,
            session_uuid TEXT NOT NULL UNIQUE, phase TEXT NOT NULL,
            terminal_cause TEXT, updated_at REAL NOT NULL)""")
        db.execute("INSERT INTO outbound_session VALUES(1,?,'unknown',NULL,1)", (uid,))
    monkeypatch.setattr(database, "DB_PATH", path)
    init_db(path)
    current = outbound_session.current()
    assert current["session_uuid"] == uid and current["phase"] == "unknown"
    assert current["phone"] == "" and current["reserved_micro"] is None
    init_db(path)
    assert outbound_session.current() == current
