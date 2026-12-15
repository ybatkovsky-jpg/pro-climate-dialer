"""Durable per-budget-period call cost reservations.

All amounts are integer micro-RUB. Unknown final cost retains the reservation
until manual reconciliation. This is a local estimated-spend control, not a
provider balance or invoice. All callers must share the same SQLite file.
"""
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from .voice_cost import MAX_MICRORUB


def amount(value):
    if type(value) is not int or not 0 <= value <= MAX_MICRORUB:
        raise ValueError("invalid micro-RUB amount")
    return value


class BudgetExceeded(RuntimeError):
    pass


class VoiceBudget:
    def __init__(self, path):
        from .private_storage import checked_path
        self.path = checked_path(path)

    def initialize(self):
        from .private_storage import private_database
        private_database(self.path, create=True)
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            from . import voice_accounting
            voice_accounting.initialize(db)
            db.execute("""
                CREATE TABLE IF NOT EXISTS voice_budget_period (
                    period TEXT PRIMARY KEY, limit_micro INTEGER NOT NULL CHECK(limit_micro>=0)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS voice_budget_call (
                    session_id TEXT PRIMARY KEY, period TEXT NOT NULL REFERENCES voice_budget_period(period),
                    tariff_revision TEXT NOT NULL, reserved_micro INTEGER NOT NULL CHECK(reserved_micro>=0),
                    settled_micro INTEGER CHECK(settled_micro>=0)
                )
            """)

    @contextmanager
    def _transaction(self):
        from .private_storage import private_database
        private_database(self.path)
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=rw", uri=True, timeout=1)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def configure_period(self, period, limit_micro):
        if not isinstance(period, str) or not period:
            raise ValueError("budget period required")
        amount(limit_micro)
        with self._transaction() as db:
            db.execute("INSERT INTO voice_budget_period VALUES (?,?)", (period, limit_micro))

    @staticmethod
    def reserve_in_transaction(db, session_id, period, tariff_revision, ceiling_micro, *, effective_at=None):
        """Reuse the accounting invariant inside the caller's SQLite transaction."""
        if any(not isinstance(v, str) or not v for v in (session_id, period, tariff_revision)):
            raise ValueError("session, period and tariff revision required")
        amount(ceiling_micro)
        row = db.execute("SELECT limit_micro FROM voice_budget_period WHERE period=?", (period,)).fetchone()
        if row is None:
            raise BudgetExceeded("budget not configured")
        if type(row[0]) is not int or not 0 <= row[0] <= MAX_MICRORUB:
            raise BudgetExceeded("invalid stored budget limit")
        # Aggregate exact integers inside SQLite instead of materializing
        # every historic reservation as a Python row on every admission.
        # A period can legitimately overrun the configured limit. SQLite SUM
        # can overflow signed int64 even though individual amounts are valid;
        # that case must still fail closed, never round using floating TOTAL().
        try:
            spent, invalid = db.execute(
                """SELECT coalesce(sum(coalesce(settled_micro,reserved_micro)),0),
                   count(CASE WHEN typeof(reserved_micro) <> 'integer'
                       OR reserved_micro NOT BETWEEN 0 AND ?
                       OR (settled_micro IS NOT NULL AND
                           (typeof(settled_micro) <> 'integer' OR settled_micro NOT BETWEEN 0 AND ?))
                       THEN 1 END)
                   FROM voice_budget_call WHERE period=?""",
                (MAX_MICRORUB, MAX_MICRORUB, period)
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "integer overflow" not in str(exc).lower():
                raise
            raise BudgetExceeded("insufficient estimated budget") from exc
        # SQLite INTEGER affinity is not a strict type constraint: a legacy
        # or externally edited row can contain REAL/TEXT and SUM coerces it.
        if invalid or type(spent) is not int or spent < 0:
            raise BudgetExceeded("invalid stored budget reservation")
        if spent + ceiling_micro > row[0]:
            raise BudgetExceeded("insufficient estimated budget")
        db.execute("INSERT INTO voice_budget_call VALUES (?,?,?,?,NULL)",
                   (session_id, period, tariff_revision, ceiling_micro))
        if effective_at is not None:
            from .voice_accounting import admit
            admit(db, session_id, tariff_revision, effective_at)

    def reserve(self, session_id, period, tariff_revision, ceiling_micro):
        with self._transaction() as db:
            self.reserve_in_transaction(db, session_id, period, tariff_revision, ceiling_micro)

    def settle(self, session_id, tariff_revision, final_micro, *, require_terminal=False):
        """Only settle after independently confirmed terminal usage.
        Unknown usage is rejected and leaves the reservation intact.
        Actual estimates above the reservation are recorded, not clipped.
        """
        amount(final_micro)
        with self._transaction() as db:
            if require_terminal and not db.execute(
                    "SELECT 1 FROM staging_budget_terminal WHERE session_id=?", (session_id,)).fetchone():
                raise RuntimeError("confirmed terminal session required for settlement")
            if db.execute("SELECT 1 FROM voice_cost_session WHERE session_id=?",(session_id,)).fetchone():
                raise ValueError("versioned session requires evidence reconciliation")
            row = db.execute("SELECT tariff_revision,settled_micro FROM voice_budget_call WHERE session_id=?",
                             (session_id,)).fetchone()
            if row is None or row[0] != tariff_revision:
                raise ValueError("unknown session or tariff revision mismatch")
            if row[1] is not None:
                if row[1] != final_micro:
                    raise ValueError("conflicting settlement")
                return
            db.execute("UPDATE voice_budget_call SET settled_micro=? WHERE session_id=?",
                       (final_micro, session_id))

    def summary(self, period):
        with self._transaction() as db:
            row = db.execute("SELECT limit_micro FROM voice_budget_period WHERE period=?", (period,)).fetchone()
            if row is None:
                raise BudgetExceeded("budget not configured")
            settled = reserved = 0
            unresolved = 0
            for hold, final in db.execute(
                    "SELECT reserved_micro,settled_micro FROM voice_budget_call WHERE period=?", (period,)):
                if final is None:
                    reserved += hold
                    unresolved += 1
                else:
                    settled += final
            return {"limit_micro": row[0], "settled_micro": settled,
                    "reserved_micro": reserved, "unresolved": unresolved,
                    "available_micro": row[0]-settled-reserved}
