"""Middleware durable suppression, bound to the admitted session."""
import time
from core.provider_state_store import ProviderStateStore
from .database import get_connection


class ContactSuppressed(RuntimeError):
    pass


def normalized(phone):
    return ProviderStateStore.normalize_phone(phone)


def assert_allowed(phone, db=None):
    if db is None:
        with get_connection() as conn:
            return assert_allowed(phone, conn)
    if db.execute("SELECT 1 FROM contact_opt_out WHERE phone=?", (normalized(phone),)).fetchone():
        raise ContactSuppressed("contact suppressed")


def suppress(session_uuid):
    """No caller-supplied phone: bind the refusal to the durable slot."""
    with get_connection() as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT phone FROM outbound_session WHERE session_uuid=?", (session_uuid,)).fetchone()
        if row is None:
            raise RuntimeError("no owned session for opt-out")
        phone = normalized(row[0])
        db.execute("INSERT OR IGNORE INTO contact_opt_out VALUES(?,?,?)",
                   (phone, session_uuid, time.time()))
