"""
Database Repository — data access layer using Repository pattern.

All database operations go through repository classes, making it
easy to swap SQLite for PostgreSQL in the future by implementing
the same interface.

Uses SQLite WAL mode for the MVP (1 CPU / 1 GB RAM).
"""

import json
import logging
import os
import sqlite3
import time
from typing import Optional
from contextlib import contextmanager

from .models import (
    CallRecord, Deal, MessageRecord, DEFCode,
    DB_PATH, init_db,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Connection helper
# ---------------------------------------------------------------------------
@contextmanager
def get_connection(db_path: Optional[str] = None):
    """Get a database connection with WAL mode."""
    path = db_path or DB_PATH
    from core.private_storage import private_database
    conn = sqlite3.connect(private_database(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Call Repository
# ---------------------------------------------------------------------------
class CallRepository:
    """Repository for CallRecord CRUD operations."""

    def create(self, record: CallRecord, *, once=False, crm_binding=None) -> int:
        """Insert a new call record. Returns the auto-generated ID."""
        with get_connection() as conn:
            cursor = conn.execute("""
                INSERT INTO calls (
                    call_id, phone, scenario, deal_id, status, outcome,
                    duration_s, ttfa_ms, turns, push_attempts, barge_ins,
                    reprompts, intents_json, hangup_cause, recording_path, recording_error,
                    started_at, answered_at, ended_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """ + (" ON CONFLICT(call_id) DO NOTHING" if once else ""), (
                record.call_id, record.phone, record.scenario,
                record.deal_id, record.status, record.outcome,
                record.duration_s, record.ttfa_ms, record.turns,
                record.push_attempts, record.barge_ins, record.reprompts,
                record.intents_json, record.hangup_cause,
                record.recording_path, record.recording_error, record.started_at,
                record.answered_at, record.ended_at,
            ))
            if cursor.rowcount and crm_binding is not None:
                from .crm_outbox import enqueue
                enqueue(conn, record, *crm_binding)
            conn.commit()
            return cursor.lastrowid if cursor.rowcount else 0

    def update(self, record: CallRecord):
        """Update an existing call record."""
        with get_connection() as conn:
            conn.execute("""
                UPDATE calls SET
                    phone=?, scenario=?, deal_id=?, status=?, outcome=?,
                    duration_s=?, ttfa_ms=?, turns=?, push_attempts=?,
                    barge_ins=?, reprompts=?, intents_json=?, hangup_cause=?,
                    recording_path=?, recording_error=?, started_at=?, answered_at=?, ended_at=?
                WHERE call_id=?
            """, (
                record.phone, record.scenario, record.deal_id,
                record.status, record.outcome, record.duration_s,
                record.ttfa_ms, record.turns, record.push_attempts,
                record.barge_ins, record.reprompts, record.intents_json,
                record.hangup_cause, record.recording_path, record.recording_error,
                record.started_at, record.answered_at, record.ended_at,
                record.call_id,
            ))
            conn.commit()

    def get_by_call_id(self, call_id: str) -> Optional[CallRecord]:
        """Get a call record by its UUID."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM calls WHERE call_id = ?", (call_id,)
            ).fetchone()
            if row:
                return self._row_to_record(row)
        return None

    def get_by_phone(self, phone: str, limit: int = 10) -> list[CallRecord]:
        """Get recent calls for a phone number."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM calls WHERE phone = ? ORDER BY created_at DESC, id DESC LIMIT ?",
                (phone, limit)
            ).fetchall()
            return [self._row_to_record(r) for r in rows]

    def get_pending(self, limit: int = 100) -> list[CallRecord]:
        """Get calls that are still in progress."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM calls WHERE status IN ('initiated', 'answered') ORDER BY created_at ASC, id ASC LIMIT ?",
                (limit,)
            ).fetchall()
            return [self._row_to_record(r) for r in rows]

    def get_stats(self, since: float = 0) -> dict:
        """Get aggregate call statistics."""
        with get_connection() as conn:
            # Keep all aggregate queries on a single SQLite read snapshot.
            conn.execute("BEGIN")
            total = conn.execute(
                "SELECT COUNT(*) FROM calls WHERE created_at >= ?", (since,)
            ).fetchone()[0]

            outcomes = conn.execute("""
                SELECT outcome, COUNT(*) as cnt
                FROM calls WHERE created_at >= ?
                GROUP BY outcome
            """, (since,)).fetchall()

            avg_duration = conn.execute(
                "SELECT AVG(duration_s) FROM calls WHERE created_at >= ? AND duration_s > 0",
                (since,)
            ).fetchone()[0] or 0

            avg_ttfa = conn.execute(
                "SELECT AVG(ttfa_ms) FROM calls WHERE created_at >= ? AND ttfa_ms IS NOT NULL",
                (since,)
            ).fetchone()[0] or 0

            return {
                "total_calls": total,
                "outcomes": {r["outcome"]: r["cnt"] for r in outcomes},
                "avg_duration_s": round(avg_duration, 1),
                "avg_ttfa_ms": round(avg_ttfa, 0),
            }

    @staticmethod
    def _row_to_record(row) -> CallRecord:
        return CallRecord(
            id=row["id"],
            call_id=row["call_id"],
            phone=row["phone"],
            scenario=row["scenario"],
            deal_id=row["deal_id"],
            status=row["status"],
            outcome=row["outcome"],
            duration_s=row["duration_s"],
            ttfa_ms=row["ttfa_ms"],
            turns=row["turns"],
            push_attempts=row["push_attempts"],
            barge_ins=row["barge_ins"],
            reprompts=row["reprompts"],
            intents_json=row["intents_json"],
            hangup_cause=row["hangup_cause"],
            recording_path=row["recording_path"],
            recording_error=row["recording_error"],
            started_at=row["started_at"],
            answered_at=row["answered_at"],
            ended_at=row["ended_at"],
            created_at=row["created_at"],
        )


# ---------------------------------------------------------------------------
# Deal Repository
# ---------------------------------------------------------------------------
class DealRepository:
    """Repository for Deal CRUD operations."""

    def create(self, deal: Deal) -> int:
        """Insert a new deal. Returns the auto-generated ID."""
        with get_connection() as conn:
            cursor = conn.execute("""
                INSERT INTO deals (
                    bitrix_deal_id, contact_name, phone, source, status,
                    scenario, last_call_id, last_call_outcome,
                    callback_at, appointment_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                deal.bitrix_deal_id, deal.contact_name, deal.phone,
                deal.source, deal.status, deal.scenario,
                deal.last_call_id, deal.last_call_outcome,
                deal.callback_at, deal.appointment_at, deal.notes,
            ))
            conn.commit()
            return cursor.lastrowid

    def update(self, deal: Deal):
        """Update an existing deal."""
        with get_connection() as conn:
            conn.execute("""
                UPDATE deals SET
                    bitrix_deal_id=?, contact_name=?, phone=?, source=?,
                    status=?, scenario=?, last_call_id=?, last_call_outcome=?,
                    callback_at=?, appointment_at=?, notes=?, updated_at=?
                WHERE id=?
            """, (
                deal.bitrix_deal_id, deal.contact_name, deal.phone,
                deal.source, deal.status, deal.scenario,
                deal.last_call_id, deal.last_call_outcome,
                deal.callback_at, deal.appointment_at, deal.notes,
                time.time(), deal.id,
            ))
            conn.commit()

    def get_by_id(self, deal_id: int) -> Optional[Deal]:
        """Get a deal by its internal ID."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM deals WHERE id = ?", (deal_id,)
            ).fetchone()
            if row:
                return self._row_to_deal(row)
        return None

    def get_by_bitrix_id(self, bitrix_deal_id: str) -> Optional[Deal]:
        """Get a deal by its Bitrix24 deal ID."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM deals WHERE bitrix_deal_id = ?", (bitrix_deal_id,)
            ).fetchone()
            if row:
                return self._row_to_deal(row)
        return None

    def get_by_phone(self, phone: str) -> Optional[Deal]:
        """Get the most recent deal for a phone number."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM deals WHERE phone = ? ORDER BY created_at DESC, id DESC LIMIT 1",
                (phone,)
            ).fetchone()
            if row:
                return self._row_to_deal(row)
        return None

    def get_due_callbacks(self, now: Optional[float] = None) -> list[Deal]:
        """Get deals that are due for a callback."""
        now = time.time() if now is None else now
        with get_connection() as conn:
            rows = conn.execute("""
                SELECT * FROM deals
                WHERE status = 'callback_scheduled'
                AND callback_at IS NOT NULL
                AND callback_at <= ?
                ORDER BY callback_at ASC, id ASC
            """, (now,)).fetchall()
            return [self._row_to_deal(r) for r in rows]

    def get_by_status(self, status: str, limit: int = 100) -> list[Deal]:
        """Get deals by status."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM deals WHERE status = ? ORDER BY updated_at DESC, id DESC LIMIT ?",
                (status, limit)
            ).fetchall()
            return [self._row_to_deal(r) for r in rows]

    @staticmethod
    def _row_to_deal(row) -> Deal:
        return Deal(
            id=row["id"],
            bitrix_deal_id=row["bitrix_deal_id"],
            contact_name=row["contact_name"],
            phone=row["phone"],
            source=row["source"],
            status=row["status"],
            scenario=row["scenario"],
            last_call_id=row["last_call_id"],
            last_call_outcome=row["last_call_outcome"],
            callback_at=row["callback_at"],
            appointment_at=row["appointment_at"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


# ---------------------------------------------------------------------------
# Message Repository
# ---------------------------------------------------------------------------
class MessageRepository:
    """Repository for MessageRecord CRUD operations."""

    def create(self, msg: MessageRecord) -> int:
        """Insert a new message record."""
        with get_connection() as conn:
            cursor = conn.execute("""
                INSERT INTO messages (
                    deal_id, channel, direction, phone, text,
                    cascade_step, sent_at, delivered_at, read_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                msg.deal_id, msg.channel, msg.direction, msg.phone,
                msg.text, msg.cascade_step, msg.sent_at,
                msg.delivered_at, msg.read_at,
            ))
            conn.commit()
            return cursor.lastrowid

    def get_by_deal(self, deal_id: int, limit: int = 50) -> list[MessageRecord]:
        """Get messages for a deal."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE deal_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
                (deal_id, limit)
            ).fetchall()
            return [self._row_to_msg(r) for r in rows]

    @staticmethod
    def _row_to_msg(row) -> MessageRecord:
        return MessageRecord(
            id=row["id"],
            deal_id=row["deal_id"],
            channel=row["channel"],
            direction=row["direction"],
            phone=row["phone"],
            text=row["text"],
            cascade_step=row["cascade_step"],
            sent_at=row["sent_at"],
            delivered_at=row["delivered_at"],
            read_at=row["read_at"],
            created_at=row["created_at"],
        )


# ---------------------------------------------------------------------------
# DEF Code Repository
# ---------------------------------------------------------------------------
class DEFCodeRepository:
    """Repository for DEF-code routing lookups."""

    def upsert(self, code: DEFCode):
        """Insert or update a DEF code entry."""
        with get_connection() as conn:
            conn.execute("""
                INSERT INTO def_codes (def_code, operator, region, route)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(def_code) DO UPDATE SET
                    operator=excluded.operator,
                    region=excluded.region,
                    route=excluded.route
            """, (code.def_code, code.operator, code.region, code.route))
            conn.commit()

    def get_route(self, phone: str) -> str:
        """
        Determine the message route for a phone number.

        Extracts the DEF code (3 digits after 8 or 7) and looks up
        the routing. Returns 'max' or 'telegram'.

        Default: МТС → MAX, others → Telegram
        """
        # Normalize phone number
        digits = ''.join(c for c in phone if c.isdigit())
        if digits.startswith('8') or digits.startswith('7'):
            def_code = digits[1:4]
        else:
            def_code = digits[:3]

        with get_connection() as conn:
            row = conn.execute(
                "SELECT route FROM def_codes WHERE def_code = ?",
                (def_code,)
            ).fetchone()
            if row:
                return row["route"]

        # Default routing for ДФО region (МТС → MAX, others → Telegram)
        # МТС DEF codes in ДФО: 914, 915, 916, 917, 918, 919, 984
        mts_codes = {"914", "915", "916", "917", "918", "919", "984"}
        if def_code in mts_codes:
            return "max"
        return "telegram"

    def get_all(self) -> list[DEFCode]:
        """Get all DEF codes."""
        with get_connection() as conn:
            rows = conn.execute("SELECT * FROM def_codes ORDER BY def_code").fetchall()
            return [
                DEFCode(
                    id=r["id"],
                    def_code=r["def_code"],
                    operator=r["operator"],
                    region=r["region"],
                    route=r["route"],
                )
                for r in rows
            ]

    def load_defaults(self):
        """Load default DEF codes for ДФО region."""
        defaults = [
            # МТС → MAX
            ("914", "МТС", "Приморский край", "max"),
            ("915", "МТС", "Хабаровский край", "max"),
            ("916", "МТС", "Амурская область", "max"),
            ("917", "МТС", "Сахалинская область", "max"),
            ("918", "МТС", "Камчатский край", "max"),
            ("919", "МТС", "Магаданская область", "max"),
            ("984", "МТС", "Приморский край", "max"),
            # Мегафон → Telegram
            ("924", "Мегафон", "Приморский край", "telegram"),
            ("925", "Мегафон", "Хабаровский край", "telegram"),
            ("926", "Мегафон", "Амурская область", "telegram"),
            # Билайн → Telegram
            ("902", "Билайн", "Приморский край", "telegram"),
            ("903", "Билайн", "Хабаровский край", "telegram"),
            ("904", "Билайн", "ДФО", "telegram"),
            ("905", "Билайн", "ДФО", "telegram"),
            ("906", "Билайн", "ДФО", "telegram"),
            # Tele2 → Telegram
            ("900", "Tele2", "Приморский край", "telegram"),
            ("901", "Tele2", "ДФО", "telegram"),
            ("950", "Tele2", "Приморский край", "telegram"),
            ("951", "Tele2", "Хабаровский край", "telegram"),
            ("977", "Tele2", "ДФО", "telegram"),
            # Yota → Telegram
            ("988", "Yota", "ДФО", "telegram"),
            ("999", "Yota", "ДФО", "telegram"),
        ]
        for def_code, operator, region, route in defaults:
            self.upsert(DEFCode(
                def_code=def_code,
                operator=operator,
                region=region,
                route=route,
            ))
        logger.info("Loaded %d default DEF codes", len(defaults))


# ---------------------------------------------------------------------------
# Singleton instances
# ---------------------------------------------------------------------------
call_repo = CallRepository()
deal_repo = DealRepository()
message_repo = MessageRepository()
def_code_repo = DEFCodeRepository()
