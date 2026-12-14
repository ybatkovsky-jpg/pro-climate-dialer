"""One explicitly approved staging smoke comment; never resend an uncertain write."""
import re
import sqlite3
import time
from contextlib import closing
from uuid import UUID

from .crm_delivery import positive_id, verify_deal
from .provider_state_store import ProviderStateStore


SCHEMA = """CREATE TABLE IF NOT EXISTS staging_smoke_outbox (
    session_uuid TEXT PRIMARY KEY,
    portal TEXT NOT NULL, deal_id TEXT NOT NULL,
    comment TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('sending','confirmed')),
    comment_id TEXT, updated_at INTEGER NOT NULL
)"""


AUTH_SCHEMA = """CREATE TABLE IF NOT EXISTS staging_smoke_authorization (
    session_uuid TEXT PRIMARY KEY, portal TEXT NOT NULL, deal_id TEXT NOT NULL,
    phone TEXT NOT NULL
)"""


def authorize_session(store, uid, args, env):
    target = approved_target(args, env)
    if target is None:
        return
    phone = ProviderStateStore.normalize_phone(args.call)
    if phone != ProviderStateStore.normalize_phone(env.get("STAGING_INTERNAL_PHONE", "")):
        raise ValueError("internal phone not authorized")
    with store._db() as db:
        db.execute(AUTH_SCHEMA)
        db.execute(SCHEMA)
        db.execute("INSERT INTO staging_smoke_authorization VALUES(?,?,?,?)",
                   (str(UUID(uid)), *target, phone))


def approved_target(args, env):
    portal = getattr(args, "crm_portal", None)
    deal = getattr(args, "crm_deal_id", None)
    confirmed = getattr(args, "confirm_test_crm", False)
    if not any((portal, deal, confirmed)):
        return None
    if (confirmed is not True or not isinstance(portal, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.bitrix24\.(?:ru|com|de|eu|kz|by)", portal)
            or portal != env.get("STAGING_SMOKE_CRM_PORTAL")
            or positive_id(deal) != env.get("STAGING_SMOKE_CRM_DEAL_ID")):
        raise ValueError("explicit allowlisted test CRM deal required")
    return portal, positive_id(deal)


def state(store, uid):
    with closing(sqlite3.connect(store.path.as_uri()+"?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='staging_smoke_outbox'").fetchone():
            return None
        row = db.execute("SELECT status FROM staging_smoke_outbox WHERE session_uuid=?", (str(UUID(uid)),)).fetchone()
        return row[0] if row else None


async def deliver(store, client, uid, args, env):
    """Only a terminal smoke session, a marked test deal and an exact allowlist match."""
    uid = str(UUID(uid))
    target = approved_target(args, env)
    if target is None:
        raise ValueError("test CRM not authorized")
    portal, deal_id = target
    phone = ProviderStateStore.normalize_phone(args.call)
    if phone != ProviderStateStore.normalize_phone(env.get("STAGING_INTERNAL_PHONE", "")):
        raise ValueError("internal phone not authorized")
    with store._db() as db:
        db.execute(SCHEMA)
        db.execute(AUTH_SCHEMA)
        bound = db.execute("SELECT portal,deal_id,phone FROM staging_smoke_authorization WHERE session_uuid=?", (uid,)).fetchone()
        if bound != (portal, deal_id, phone):
            raise RuntimeError("smoke CRM authorization mismatch")
        if not db.execute("SELECT 1 FROM staging_budget_terminal WHERE session_id=?", (uid,)).fetchone():
            raise RuntimeError("terminal smoke session required")
        if db.execute("SELECT 1 FROM staging_smoke_outbox WHERE session_uuid=?", (uid,)).fetchone():
            raise RuntimeError("smoke CRM already claimed; do not resend")
    # The allowlist is necessary, but an ordinary deal with the same phone is not sufficient.
    await verify_deal(client, portal, deal_id, phone, title_prefix="[DIALER TEST] ")
    comment = "DIALER SMOKE — INTERNAL TEST ONLY\nUUID: " + uid
    with store._db() as db:
        db.execute(SCHEMA)
        db.execute(AUTH_SCHEMA)
        bound = db.execute("SELECT portal,deal_id,phone FROM staging_smoke_authorization WHERE session_uuid=?", (uid,)).fetchone()
        if bound != (portal, deal_id, phone):
            raise RuntimeError("smoke CRM authorization mismatch")
        if not db.execute("SELECT 1 FROM staging_budget_terminal WHERE session_id=?", (uid,)).fetchone():
            raise RuntimeError("terminal smoke session required")
        db.execute("INSERT INTO staging_smoke_outbox VALUES (?,?,?,?,'sending',NULL,?)",
                   (uid, portal, deal_id, comment, int(time.time())))
    receipt = positive_id(await client.staging_call(portal, "crm.timeline.comment.add", {
        "fields": {"ENTITY_ID": deal_id, "ENTITY_TYPE": "deal", "COMMENT": comment}}))
    # Save the receipt before the readback so a lost verification response can
    # be reconciled later without another remote write.
    with store._db() as db:
        if db.execute("""UPDATE staging_smoke_outbox SET comment_id=?,updated_at=?
            WHERE session_uuid=? AND status='sending' AND comment_id IS NULL""",
            (receipt, int(time.time()), uid)).rowcount != 1:
            raise RuntimeError("smoke CRM receipt conflict")
    await _confirm_readback(store, client, uid, portal, deal_id, comment, receipt)


async def _confirm_readback(store, client, uid, portal, deal_id, comment, receipt):
    item = await client.staging_call(portal, "crm.timeline.comment.get", {"id": receipt})
    if (not isinstance(item, dict) or positive_id(item.get("ID")) != receipt
            or positive_id(item.get("ENTITY_ID")) != deal_id or item.get("ENTITY_TYPE") != "deal"
            or item.get("COMMENT") != comment):
        raise RuntimeError("smoke comment not verified")
    with store._db() as db:
        changed = db.execute("""UPDATE staging_smoke_outbox SET status='confirmed',comment_id=?,updated_at=?
            WHERE session_uuid=? AND portal=? AND deal_id=? AND status='sending'
              AND (comment_id IS NULL OR comment_id=?)""",
            (receipt, int(time.time()), uid, portal, deal_id, receipt))
        if changed.rowcount != 1:
            raise RuntimeError("smoke CRM state conflict")


async def reconcile(store, client, uid, args, env, comment_id):
    """Explicit read-only remote reconciliation; never create another comment."""
    uid = str(UUID(uid))
    receipt = positive_id(comment_id)
    target = approved_target(args, env)
    if target is None:
        raise ValueError("test CRM not authorized")
    portal, deal_id = target
    phone = ProviderStateStore.normalize_phone(env.get("STAGING_INTERNAL_PHONE", ""))
    with store._db() as db:
        db.execute(SCHEMA)
        db.execute(AUTH_SCHEMA)
        bound = db.execute("SELECT portal,deal_id,phone FROM staging_smoke_authorization WHERE session_uuid=?",
                           (uid,)).fetchone()
        row = db.execute("""SELECT portal,deal_id,comment,status,comment_id
            FROM staging_smoke_outbox WHERE session_uuid=?""", (uid,)).fetchone()
        if bound != (portal, deal_id, phone) or not row or tuple(row[:2]) != target:
            raise RuntimeError("no matching smoke CRM delivery")
        if row[4] is not None and row[4] != receipt:
            raise RuntimeError("smoke CRM receipt mismatch")
        if row[3] == "confirmed":
            return
    await _confirm_readback(store, client, uid, portal, deal_id, row[2], receipt)
