"""Durable single-slot guard for uncertain middleware originate and restart.

Never interpret missing transport, a timeout or a local hangup as proof of
remote termination. Only an explicit rejection or a correlated terminal
event plus persisted result releases the slot.
"""
import time
import asyncio
import logging
from uuid import UUID
from .database import get_connection

logger = logging.getLogger(__name__)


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


def _record_reconciliation(db, session_uuid, decision, basis):
    now = time.time()
    db.execute("""INSERT INTO outbound_reconciliation_audit
        (session_uuid,checked_at,decision,basis) VALUES(?,?,?,?)""",
        (session_uuid, now, decision, basis))
    return {"session_uuid": session_uuid, "checked_at": now,
            "decision": decision, "basis": basis}


def _apply_reconciliation(session_uuid, observed, snapshot):
    """CAS against the exact slot observed before network I/O; no stale release."""
    with get_connection() as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT session_uuid,phase,updated_at FROM outbound_session WHERE slot=1").fetchone()
        if row is None or tuple(row) != snapshot:
            result = _record_reconciliation(db, session_uuid, "conflict", "slot_changed_during_check")
        elif observed == "false":
            db.execute("""UPDATE outbound_session SET phase='terminal',
                terminal_cause='confirmed_absent',updated_at=? WHERE session_uuid=?""",
                (time.time(), session_uuid))
            # A crash can precede the completion callback. Preserve a minimal
            # failed record, never invent a commercial outcome or overwrite history.
            db.execute("""INSERT INTO calls (call_id,phone,status,outcome,hangup_cause,ended_at)
                SELECT ?, '', 'failed', 'technical_failure', 'confirmed_absent', ?
                WHERE NOT EXISTS (SELECT 1 FROM calls WHERE call_id=?)""",
                (session_uuid, time.time(), session_uuid))
            db.execute("DELETE FROM outbound_session WHERE session_uuid=? AND phase='terminal'", (session_uuid,))
            result = _record_reconciliation(db, session_uuid, "released", "confirmed_absent: uuid_exists=false")
        elif observed == "true":
            result = _record_reconciliation(db, session_uuid, "channel_exists", "uuid_exists=true")
        else:
            result = _record_reconciliation(db, session_uuid, "unavailable", observed)
    logger.info("Outbound reconciliation %s", result)
    return result


async def query_channel(session_uuid):
    """Fresh command-only connection, never reconnect or resume a conversation."""
    from core.legacy_esl import LegacyESLClient
    from core.esl_client import ESL_HOST, ESL_PORT, ESL_PASSWORD
    client = LegacyESLClient(ESL_HOST, ESL_PORT, ESL_PASSWORD, timeout=5.0)
    try:
        async with asyncio.timeout(12):
            await client.connect()
            return await client.api("uuid_exists " + str(UUID(session_uuid)))
    finally:
        client.close()


async def reconcile(session_uuid):
    session_uuid = str(UUID(session_uuid))
    with get_connection() as db:
        row = db.execute("SELECT session_uuid,phase,updated_at FROM outbound_session WHERE slot=1").fetchone()
        snapshot = tuple(row) if row else None
    if not snapshot or snapshot[0] != session_uuid:
        with get_connection() as db, db:
            result = _record_reconciliation(db, session_uuid, "conflict", "no_matching_slot")
        logger.info("Outbound reconciliation %s", result)
        return result
    try:
        reply = await asyncio.wait_for(query_channel(session_uuid), timeout=15)
        observed = reply.strip() if isinstance(reply, str) else ""
        if observed not in ("true", "false"):
            observed = "invalid_uuid_exists_response"
    except Exception as exc:
        observed = "query_failed:" + type(exc).__name__
    return _apply_reconciliation(session_uuid, observed, snapshot)
