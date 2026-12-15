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
from uuid import UUID, uuid4
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from .voice_budget import VoiceBudget, amount


@dataclass
class SelectionState:
    active: tuple[str, str, str] | None = None  # session, profile, revision
    blocked: set[str] = field(default_factory=set)


class ProviderStateStore:
    def __init__(self, path):
        from .private_storage import checked_path
        self.path = checked_path(path)

    def initialize(self):
        """Explicit first-time initialization; never resets existing state."""
        # Create with restrictive permissions before SQLite opens the file.
        from .private_storage import private_database
        private_database(self.path, create=True)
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

            db.execute("""
                CREATE TABLE IF NOT EXISTS staging_sales_quote (
                    session_uuid TEXT PRIMARY KEY REFERENCES staging_sales_result(session_uuid),
                    payload TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS staging_crm_delivery (
                    session_uuid TEXT PRIMARY KEY REFERENCES staging_sales_result(session_uuid),
                    portal TEXT NOT NULL,
                    deal_id TEXT NOT NULL,
                    comment TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('sending','confirmed')),
                    comment_id TEXT,
                    updated_at INTEGER NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS staging_budget_terminal (
                    session_id TEXT PRIMARY KEY
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS staging_call_queue (
                    job_id TEXT PRIMARY KEY, phone TEXT NOT NULL,
                    profile_id TEXT NOT NULL, period TEXT NOT NULL,
                    tariff_revision TEXT NOT NULL, reserve_micro INTEGER NOT NULL,
                    not_before INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','claimed','terminal','cancelled')),
                    session_uuid TEXT UNIQUE, updated_at INTEGER NOT NULL
                )
            """)
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS staging_queue_one_open_phone
                ON staging_call_queue(phone) WHERE status IN ('pending','claimed')""")
        VoiceBudget(self.path).initialize()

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
        from .private_storage import private_database
        private_database(self.path)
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


    @staticmethod
    def _require_quote_target(db, session_uuid):
        row = db.execute("SELECT phone,payload,terminal_confirmed FROM staging_sales_result WHERE session_uuid=?",
                         (session_uuid,)).fetchone()
        if row is None or row[2] != 1:
            raise RuntimeError("confirmed terminal sales session required")
        snapshot = json.loads(row[1])
        if (snapshot.get("outcome") != "qualified_draft"
                or snapshot.get("contact_consent_observed") is not True
                or snapshot.get("opt_out_requested") is not False
                or snapshot.get("dialogue_terminal") is not True):
            raise RuntimeError("qualified consented draft required")
        if db.execute("SELECT 1 FROM staging_do_not_contact WHERE phone=?", (row[0],)).fetchone():
            raise RuntimeError("contact suppressed")

    def require_quote_target(self, session_uuid):
        with self._db() as db:
            self._require_quote_target(db, str(UUID(session_uuid)))

    def save_preliminary_total(self, session_uuid, quote, parameters):
        from .commercial_sources import rub
        session_uuid = str(UUID(session_uuid))
        if (quote.get("schema") != "dialer-preliminary-total-v1"
                or quote.get("status") != "review_required"
                or quote.get("currency") != "RUB"
                or any(quote.get(flag) is not False for flag in (
                    "margin_checked", "final_price_confirmed", "auto_send_allowed"))
                or rub(quote["equipment"]["price"]) + rub(quote["installation"]["total"]) != rub(quote["total"])):
            raise ValueError("invalid preliminary total")
        encoded = json.dumps({"quote": quote, "operator_confirmed_parameters": parameters},
                             ensure_ascii=False, allow_nan=False, sort_keys=True)
        if len(encoded.encode("utf-8")) > 262144:
            raise ValueError("quote snapshot too large")
        with self._db() as db:
            # Recheck after network requests: consent/suppression may have changed.
            self._require_quote_target(db, session_uuid)
            db.execute("""INSERT INTO staging_sales_quote VALUES (?,?,?)
                ON CONFLICT(session_uuid) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at""",
                (session_uuid, encoded, int(time.time())))

    def preliminary_total(self, session_uuid):
        with self._db() as db:
            session_uuid = str(UUID(session_uuid))
            self._require_quote_target(db, session_uuid)
            row = db.execute("SELECT payload FROM staging_sales_quote WHERE session_uuid=?",
                             (session_uuid,)).fetchone()
            return json.loads(row[0]) if row else None

    def _crm_material(self, db, session_uuid):
        self._require_quote_target(db, session_uuid)
        phone, payload = db.execute(
            "SELECT phone,payload FROM staging_sales_result WHERE session_uuid=?",
            (session_uuid,)).fetchone()
        row = db.execute("SELECT payload FROM staging_sales_quote WHERE session_uuid=?",
                         (session_uuid,)).fetchone()
        return {"phone": phone, "snapshot": json.loads(payload),
                "draft": json.loads(row[0]) if row else None}

    def crm_material(self, session_uuid):
        with self._db() as db:
            return self._crm_material(db, str(UUID(session_uuid)))

    def claim_crm_delivery(self, session_uuid, portal, deal_id, comment, material):
        session_uuid = str(UUID(session_uuid))
        if (not isinstance(comment, str) or not comment or len(comment) > 8000
                or not isinstance(deal_id, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", deal_id)):
            raise ValueError("invalid delivery")
        with self._db() as db:
            if db.execute("SELECT 1 FROM staging_crm_delivery WHERE session_uuid=?",
                          (session_uuid,)).fetchone():
                raise RuntimeError("CRM delivery already claimed; reconcile, do not resend")
            if self._crm_material(db, session_uuid) != material:
                raise RuntimeError("sales material changed; review again")
            db.execute("INSERT INTO staging_crm_delivery VALUES (?,?,?,?,'sending',NULL,?)",
                       (session_uuid, portal, deal_id, comment, int(time.time())))

    def crm_delivery(self, session_uuid):
        with self._db() as db:
            row = db.execute("""SELECT portal,deal_id,comment,status,comment_id
                FROM staging_crm_delivery WHERE session_uuid=?""",
                (str(UUID(session_uuid)),)).fetchone()
            return dict(zip(("portal","deal_id","comment","status","comment_id"),row)) if row else None

    def confirm_crm_delivery(self, session_uuid, portal, deal_id, comment_id):
        if not isinstance(comment_id, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", comment_id):
            raise ValueError("valid comment ID required")
        with self._db() as db:
            cursor = db.execute("""UPDATE staging_crm_delivery
                SET status='confirmed',comment_id=?,updated_at=?
                WHERE session_uuid=? AND portal=? AND deal_id=? AND status='sending'""",
                (comment_id, int(time.time()), str(UUID(session_uuid)), portal, deal_id))
            if cursor.rowcount != 1:
                raise RuntimeError("no matching unresolved delivery")

    def enqueue_test_call(self, phone, profile_id, budget_hold, not_before, expires_at):
        """One explicitly authorized internal test call, never a retry."""
        phone = self.normalize_phone(phone)
        period, revision, ceiling = budget_hold
        now = int(time.time())
        if (profile_id not in ("duplex_probe", "duplex_local", "duplex_yandex")
                or type(not_before) is not int or type(expires_at) is not int
                or not now - 60 <= not_before < expires_at
                or expires_at - not_before > 86400 or expires_at > now + 604800
                or not isinstance(period, str) or not period
                or not isinstance(revision, str) or not revision
                or amount(ceiling) <= 0):
            raise ValueError("invalid authorized queue job")
        job = str(uuid4())
        with self._db() as db:
            if db.execute("SELECT 1 FROM staging_do_not_contact WHERE phone=?", (phone,)).fetchone():
                raise RuntimeError("contact suppressed")
            if not db.execute("SELECT 1 FROM voice_budget_period WHERE period=?", (period,)).fetchone():
                raise RuntimeError("budget not configured")
            db.execute("""INSERT INTO staging_call_queue
                VALUES (?,?,?,?,?,?,?,?,'pending',NULL,?)""",
                (job, phone, profile_id, period, revision, ceiling, not_before, expires_at, now))
        return job

    def next_test_call(self, profile_id):
        """Read only: claim is revalidated atomically when run_one_call starts."""
        now = int(time.time())
        with self._db() as db:
            row = db.execute("""SELECT job_id,phone,period,tariff_revision,reserve_micro
                FROM staging_call_queue q WHERE profile_id=? AND status='pending'
                AND not_before<=? AND expires_at>?
                AND NOT EXISTS (SELECT 1 FROM staging_do_not_contact d WHERE d.phone=q.phone)
                ORDER BY not_before,job_id LIMIT 1""", (profile_id, now, now)).fetchone()
        if row is None:
            return None
        return {"job_id": row[0], "phone": row[1], "budget_hold": tuple(row[2:])}

    def queue_status(self):
        now = int(time.time())
        with self._db() as db:
            rows = db.execute("""SELECT job_id,profile_id,status,not_before,expires_at,session_uuid
                FROM staging_call_queue ORDER BY not_before,job_id LIMIT 100""").fetchall()
            counts = dict(db.execute("SELECT status,count(*) FROM staging_call_queue GROUP BY status"))
            expired = db.execute("SELECT count(*) FROM staging_call_queue WHERE status='pending' AND expires_at<=?", (now,)).fetchone()[0]
        return {"counts": counts, "expired_pending": expired,
                "jobs": [dict(zip(("job_id","profile_id","status","not_before","expires_at","session_uuid"), row)) for row in rows]}

    def cancel_test_call(self, job_id):
        with self._db() as db:
            cursor = db.execute("UPDATE staging_call_queue SET status='cancelled',updated_at=? WHERE job_id=? AND status='pending'",
                                (int(time.time()), str(UUID(job_id))))
            if cursor.rowcount != 1:
                raise RuntimeError("only a pending job may be cancelled")

    def verify_queued_originate(self, job_id, session_uuid):
        with self._db() as db:
            row = db.execute("""SELECT phone,expires_at FROM staging_call_queue
                WHERE job_id=? AND session_uuid=? AND status='claimed'""",
                (str(UUID(job_id)), str(UUID(session_uuid)))).fetchone()
            owned = db.execute("SELECT session_id FROM voice_reservation WHERE id=1").fetchone()
            if row is None or row[1] <= int(time.time()) or owned != (str(UUID(session_uuid)),):
                raise RuntimeError("queued authorization expired or missing")
            if db.execute("SELECT 1 FROM staging_do_not_contact WHERE phone=?", (row[0],)).fetchone():
                raise RuntimeError("contact suppressed")

    @contextmanager
    def transaction(self, *, contact_phone=None, budget_hold=None, terminal_confirmed=False, queue_job=None, effective_at=None):
        from .private_storage import private_database
        private_database(self.path)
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
            if state.active is not None and state.active != active:
                # The external marker survives restoring an older SQLite file.
                # This check shares the reservation's BEGIN IMMEDIATE transaction.
                from .rollback_guard import assert_admission_open
                assert_admission_open(self.path)
            if budget_hold is not None:
                if active is not None or state.active is None or contact_phone is None:
                    raise RuntimeError("budget hold requires a new owned call")
                period, tariff_revision, ceiling = budget_hold
                if amount(ceiling) <= 0:
                    raise ValueError("positive approved call estimate required")
                VoiceBudget.reserve_in_transaction(db, state.active[0], period, tariff_revision, ceiling, effective_at=effective_at)
            if queue_job is not None:
                if budget_hold is None or active is not None or state.active is None or contact_phone is None:
                    raise RuntimeError("queued job requires atomic call and budget reservation")
                now = int(time.time())
                row = db.execute("""SELECT phone,profile_id,period,tariff_revision,reserve_micro,not_before,expires_at,status
                    FROM staging_call_queue WHERE job_id=?""", (str(UUID(queue_job)),)).fetchone()
                if (row is None or row[:5] != (phone,state.active[1],*budget_hold)
                        or not row[5] <= now < row[6] or row[7] != "pending"):
                    raise RuntimeError("queued job unavailable or changed")
                last = db.execute("SELECT max(updated_at) FROM staging_call_queue WHERE status='terminal'").fetchone()[0]
                if last is not None and now - last < 30:
                    raise RuntimeError("queued call interval not elapsed")
                db.execute("UPDATE staging_call_queue SET status='claimed',session_uuid=?,updated_at=? WHERE job_id=?",
                           (state.active[0],now,str(UUID(queue_job))))
            if state.active != active:
                if active is not None and db.execute(
                        "SELECT 1 FROM voice_budget_call WHERE session_id=?", (active[0],)).fetchone():
                    if state.active is not None or not terminal_confirmed:
                        raise RuntimeError("budgeted call requires confirmed terminal release")
                if active is not None and state.active is None:
                    if terminal_confirmed:
                        from .voice_accounting import terminal
                        terminal(db,active[0])
                        db.execute("INSERT OR IGNORE INTO staging_budget_terminal SELECT session_id FROM voice_budget_call WHERE session_id=?", (active[0],))
                        db.execute("UPDATE staging_call_queue SET status='terminal',updated_at=? WHERE session_uuid=? AND status='claimed'", (int(time.time()),active[0]))
                    db.execute("UPDATE staging_sales_result SET terminal_confirmed=1 WHERE session_uuid=?", (active[0],))
                db.execute("DELETE FROM voice_reservation WHERE id=1")
                if state.active is not None:
                    db.execute("INSERT INTO voice_reservation VALUES (1,?,?,?)", state.active)
            for profile in state.blocked - blocked:
                db.execute("INSERT INTO voice_quarantine VALUES (?)", (profile,))
            for profile in blocked - state.blocked:
                db.execute("DELETE FROM voice_quarantine WHERE profile_id=?", (profile,))
