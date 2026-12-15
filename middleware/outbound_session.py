"""Durable single-slot guard for uncertain middleware originate and restart.

Never interpret missing transport, a timeout or a local hangup as proof of
remote termination. Only an explicit rejection or a correlated terminal
event plus persisted result releases the slot.
"""
import time
import asyncio
import logging
import os
import re
from core.voice_budget import VoiceBudget
from core.staging_budget_args import budget_rub
from uuid import UUID
from .database import get_connection
from . import database
from core.rollback_guard import (assert_admission_open, database_identity,
                                 reconciliation_guard, ReconciliationBusy)

logger = logging.getLogger(__name__)


def current():
    with get_connection() as db:
        row = db.execute("SELECT session_uuid,phase,terminal_cause,phone,scenario,budget_period,tariff_revision,reserved_micro FROM outbound_session WHERE slot=1").fetchone()
        return dict(row) if row else None


def configured_budget():
    """Only operator configuration supplies a reservation; API/event input cannot."""
    period = os.getenv("DIALER_BUDGET_PERIOD")
    revision = os.getenv("DIALER_TARIFF_REVISION")
    reserve = os.getenv("DIALER_RESERVE_RUB")
    if not any((period, revision, reserve)):
        return None  # Offline legacy path only; production media gate remains closed.
    if not all((period, revision, reserve)):
        raise ValueError("incomplete operator budget configuration")
    micro = budget_rub(reserve)
    if micro <= 0:
        raise ValueError("positive budget reserve required")
    return period, revision, micro


def claim(session_uuid, *, phone="", scenario="", budget_hold=None):
    session_uuid = str(UUID(session_uuid))
    with get_connection() as db, db:
        db.execute("BEGIN IMMEDIATE")
        assert_admission_open(db.execute("PRAGMA database_list").fetchone()[2])
        if db.execute("SELECT 1 FROM outbound_session WHERE slot=1").fetchone():
            raise RuntimeError("unresolved outbound session")
        if phone or scenario:
            from core.telephony_contract import number
            number(phone, "destination")
            from .contact_consent import assert_allowed
            assert_allowed(phone, db)
            if not isinstance(scenario, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", scenario):
                raise ValueError("invalid scenario")
        period, revision, ceiling = budget_hold if budget_hold is not None else (None, None, None)
        if budget_hold is not None:
            VoiceBudget.reserve_in_transaction(db, session_uuid, period, revision, ceiling,
                effective_at=int(time.time()) if os.getenv('DIALER_REQUIRE_VERSIONED_TARIFF')=='1' else None)
        db.execute("""INSERT INTO outbound_session
            (slot,session_uuid,phase,terminal_cause,updated_at,phone,scenario,budget_period,tariff_revision,reserved_micro)
            VALUES(1,?,'originating',NULL,?,?,?,?,?,?)""",
            (session_uuid, time.time(), phone, scenario, period, revision, ceiling))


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
        from core.voice_accounting import terminal
        if db.execute("SELECT 1 FROM outbound_session WHERE session_uuid=? AND phase='terminal' AND EXISTS(SELECT 1 FROM calls WHERE call_id=?)",(session_uuid,session_uuid)).fetchone():
            terminal(db,session_uuid)
        return db.execute("""DELETE FROM outbound_session WHERE session_uuid=? AND phase='terminal'
            AND EXISTS (SELECT 1 FROM calls WHERE call_id=?)""", (session_uuid, session_uuid)).rowcount == 1


def _record_reconciliation(db, session_uuid, decision, basis):
    now = time.time()
    db.execute("""INSERT INTO outbound_reconciliation_audit
        (session_uuid,checked_at,decision,basis) VALUES(?,?,?,?)""",
        (session_uuid, now, decision, basis))
    return {"session_uuid": session_uuid, "checked_at": now,
            "decision": decision, "basis": basis}


def _generation_conflict(session_uuid):
    return {"session_uuid": session_uuid, "checked_at": time.time(),
            "decision": "conflict", "basis": "database_changed_during_check"}


def _same_generation(path, identity):
    try:
        return database_identity(path) == database_identity(database.DB_PATH) == identity
    except (OSError, ValueError):
        return False


def _apply_reconciliation(session_uuid, observed, snapshot, path, identity, assert_owned):
    """CAS against the exact slot and generation observed before network I/O."""
    with get_connection(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        assert_owned()
        # A check outside get_connection leaves a second TOCTOU gap.
        if not _same_generation(path, identity):
            return _generation_conflict(session_uuid)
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
                SELECT session_uuid,phone,'failed','technical_failure','confirmed_absent',?
                FROM outbound_session WHERE session_uuid=? AND NOT EXISTS
                (SELECT 1 FROM calls WHERE call_id=?)""",
                (time.time(), session_uuid, session_uuid))
            from core.voice_accounting import terminal
            terminal(db,session_uuid)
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
    from core.secret_config import require_secret
    client = LegacyESLClient(ESL_HOST, ESL_PORT, require_secret("ESL_PASSWORD", ESL_PASSWORD), timeout=5.0)
    try:
        async with asyncio.timeout(12):
            await client.connect()
            return await client.api("uuid_exists " + str(UUID(session_uuid)))
    finally:
        client.close()


async def reconcile(session_uuid):
    session_uuid = str(UUID(session_uuid))
    path = database.DB_PATH
    try:
        with reconciliation_guard(path) as assert_owned:
            identity = database_identity(path)
            return await _reconcile_owned(session_uuid, path, identity, assert_owned)
    except ReconciliationBusy:
        return {"session_uuid": session_uuid, "checked_at": time.time(),
                "decision": "conflict", "basis": "reconciliation_or_rollback_in_progress"}


async def _reconcile_owned(session_uuid, path, identity, assert_owned):
    with get_connection(path) as db:
        assert_owned()
        if not _same_generation(path, identity):
            return _generation_conflict(session_uuid)
        row = db.execute("SELECT session_uuid,phase,updated_at FROM outbound_session WHERE slot=1").fetchone()
        snapshot = tuple(row) if row else None
    if not snapshot or snapshot[0] != session_uuid:
        with get_connection(path) as db, db:
            db.execute("BEGIN IMMEDIATE")
            assert_owned()
            if not _same_generation(path, identity):
                return _generation_conflict(session_uuid)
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
    # A reply belongs to the exact database generation queried before I/O.
    # An external replacement outside the cooperating rollback protocol
    # must not turn old switch evidence into a release in a restored DB.
    assert_owned()
    if not _same_generation(path, identity):
        return _generation_conflict(session_uuid)
    return _apply_reconciliation(session_uuid, observed, snapshot, path, identity, assert_owned)
