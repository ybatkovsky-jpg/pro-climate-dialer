"""Durable single-slot guard for uncertain middleware originate and restart.

Never interpret missing transport, a timeout or a local hangup as proof of
remote termination. Only an explicit rejection or a correlated terminal
event plus persisted result releases the slot.
"""
import time
from uuid import UUID
from .database import get_connection


def current():
    with get_connection() as db:
        row = db.execute("SELECT session_uuid,phase,terminal_cause FROM outbound_session WHERE slot=1").fetchone()
        return dict(row) if row else None


def claim(session_uuid):
    session_uuid = str(UUID(session_uuid))
    with get_connection() as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM outbound_session WHERE slot=1").fetchone():
            raise RuntimeError("unresolved outbound session")
        db.execute("INSERT INTO outbound_session VALUES(1,?,'originating',NULL,?)",
                   (session_uuid, time.time()))


def transition(session_uuid, phase, cause=None):
    if phase not in ("acknowledged", "answered", "terminal", "unknown"):
        raise ValueError("invalid session phase")
    with get_connection() as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT phase FROM outbound_session WHERE session_uuid=?", (session_uuid,)).fetchone()
        if not row:
            return False
        previous = row[0]
        if previous == "terminal":
            return False
        if phase == "acknowledged" and previous != "originating":
            return False
        if phase == "answered" and previous not in ("originating", "acknowledged"):
            return False
        db.execute("UPDATE outbound_session SET phase=?,terminal_cause=?,updated_at=? WHERE session_uuid=?",
                   (phase, cause, time.time(), session_uuid))
        return True


def release_completed(session_uuid):
    """Release only after remote terminal evidence AND local result persistence."""
    with get_connection() as db, db:
        db.execute("BEGIN IMMEDIATE")
        return db.execute("""DELETE FROM outbound_session WHERE session_uuid=? AND phase='terminal'
            AND EXISTS (SELECT 1 FROM calls WHERE call_id=?)""", (session_uuid, session_uuid)).rowcount == 1
