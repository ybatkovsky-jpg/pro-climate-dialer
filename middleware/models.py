"""
Database Models — SQLite schema and ORM-like models.

Uses Repository pattern for future PostgreSQL migration.
SQLite with WAL mode for MVP (1 CPU / 1 GB RAM).
"""

import json
import logging
import os
import sqlite3
import time
from dataclasses import dataclass, field, asdict
from typing import Optional
from enum import Enum

logger = logging.getLogger(__name__)

DB_PATH = os.getenv("DB_PATH", os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "db", "dialer.db"
))


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------
class CallOutcome(Enum):
    APPOINTMENT = "appointment"
    CALLBACK = "callback"
    REFUSAL = "refusal"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    TRANSFER = "transfer"
    TIMEOUT = "timeout"
    ERROR = "error"
    CALLER_HANGUP = "caller_hangup"


class DealStatus(Enum):
    NEW = "new"
    IN_PROGRESS = "in_progress"
    APPOINTMENT_SET = "appointment_set"
    CALLBACK_SCHEDULED = "callback_scheduled"
    CLOSED_WON = "closed_won"
    CLOSED_LOST = "closed_lost"


class MessageType(Enum):
    MAX = "max"           # MAX messenger (ЧтоCRM)
    TELEGRAM = "telegram"  # Telegram (ЧтоCRM)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------
@dataclass
class CallRecord:
    """Record of a completed call."""
    id: Optional[int] = None
    call_id: str = ""              # UUID
    phone: str = ""
    scenario: str = ""
    deal_id: Optional[int] = None  # FK to Deal
    status: str = "initiated"      # initiated, answered, completed, failed
    outcome: str = ""              # CallOutcome value
    duration_s: float = 0.0
    ttfa_ms: Optional[float] = None
    turns: int = 0
    push_attempts: int = 0
    barge_ins: int = 0
    reprompts: int = 0
    intents_json: str = "[]"       # JSON array of intent strings
    hangup_cause: str = ""
    recording_path: str = ""
    recording_error: str = ""
    started_at: float = 0.0
    answered_at: float = 0.0
    ended_at: float = 0.0
    created_at: float = field(default_factory=time.time)

    @property
    def intents(self) -> list[str]:
        return json.loads(self.intents_json) if self.intents_json else []

    @intents.setter
    def intents(self, value: list[str]):
        self.intents_json = json.dumps(value, ensure_ascii=False)


@dataclass
class Deal:
    """Deal / lead record linked to Bitrix24."""
    id: Optional[int] = None
    bitrix_deal_id: Optional[str] = None  # Bitrix24 deal ID
    contact_name: str = ""
    phone: str = ""
    source: str = "call"             # call, message, manual
    status: str = DealStatus.NEW.value
    scenario: str = "cold_call"
    last_call_id: Optional[str] = None
    last_call_outcome: str = ""
    callback_at: Optional[float] = None  # Unix timestamp
    appointment_at: Optional[float] = None
    notes: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)


@dataclass
class MessageRecord:
    """Record of a text message (MAX / Telegram via ЧтоCRM)."""
    id: Optional[int] = None
    deal_id: Optional[int] = None
    channel: str = ""                # MessageType value
    direction: str = "outbound"      # inbound, outbound
    phone: str = ""
    text: str = ""
    cascade_step: int = 0
    sent_at: Optional[float] = None
    delivered_at: Optional[float] = None
    read_at: Optional[float] = None
    created_at: float = field(default_factory=time.time)


@dataclass
class DEFCode:
    """DEF-code to operator mapping for cascade routing."""
    id: Optional[int] = None
    def_code: str = ""              # e.g. "914"
    operator: str = ""              # e.g. "МТС", "Мегафон", "Билайн"
    region: str = ""                # e.g. "Приморский край"
    route: str = "max"              # "max" or "telegram"


# ---------------------------------------------------------------------------
# Database initialization
# ---------------------------------------------------------------------------
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS contact_opt_out (
    phone TEXT PRIMARY KEY, session_uuid TEXT NOT NULL, requested_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS outbound_queue_jobs (
    job_id TEXT PRIMARY KEY, phone TEXT NOT NULL, phone_key TEXT NOT NULL,
    deal_id INTEGER, scenario TEXT NOT NULL, priority INTEGER NOT NULL,
    attempt INTEGER NOT NULL CHECK(attempt>=0), next_allowed_at REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','scheduled','in_progress',
        'completed','failed','interrupted','cancelled')),
    contact_name TEXT, reason TEXT NOT NULL DEFAULT '', session_uuid TEXT UNIQUE,
    added_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS outbound_queue_open_phone
    ON outbound_queue_jobs(phone_key) WHERE status IN ('pending','scheduled','in_progress');
CREATE UNIQUE INDEX IF NOT EXISTS outbound_queue_single_claim
    ON outbound_queue_jobs(status) WHERE status='in_progress';
CREATE TABLE IF NOT EXISTS outbound_phone_attempts (
    phone_key TEXT PRIMARY KEY, attempts INTEGER NOT NULL CHECK(attempts>=0)
);
CREATE TABLE IF NOT EXISTS outbound_queue_runtime (
    id INTEGER PRIMARY KEY CHECK(id=1), last_call_at REAL NOT NULL
);
INSERT OR IGNORE INTO outbound_queue_runtime VALUES(1,0);
CREATE TABLE IF NOT EXISTS outbound_session (
    slot INTEGER PRIMARY KEY CHECK(slot=1),
    session_uuid TEXT NOT NULL UNIQUE,
    phase TEXT NOT NULL CHECK(phase IN ('originating','acknowledged','answered','terminal','unknown')),
    terminal_cause TEXT,
    updated_at REAL NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    scenario TEXT NOT NULL DEFAULT '',
    budget_period TEXT,
    tariff_revision TEXT,
    reserved_micro INTEGER
);
CREATE TABLE IF NOT EXISTS voice_budget_period (
    period TEXT PRIMARY KEY, limit_micro INTEGER NOT NULL CHECK(limit_micro>=0)
);
CREATE TABLE IF NOT EXISTS voice_budget_call (
    session_id TEXT PRIMARY KEY, period TEXT NOT NULL REFERENCES voice_budget_period(period),
    tariff_revision TEXT NOT NULL, reserved_micro INTEGER NOT NULL CHECK(reserved_micro>=0),
    settled_micro INTEGER CHECK(settled_micro>=0)
);
CREATE TABLE IF NOT EXISTS outbound_reconciliation_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_uuid TEXT NOT NULL,
    checked_at REAL NOT NULL,
    decision TEXT NOT NULL,
    basis TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id TEXT UNIQUE NOT NULL,
    phone TEXT NOT NULL,
    scenario TEXT NOT NULL DEFAULT 'cold_call',
    deal_id INTEGER,
    status TEXT NOT NULL DEFAULT 'initiated',
    outcome TEXT NOT NULL DEFAULT '',
    duration_s REAL NOT NULL DEFAULT 0.0,
    ttfa_ms REAL,
    turns INTEGER NOT NULL DEFAULT 0,
    push_attempts INTEGER NOT NULL DEFAULT 0,
    barge_ins INTEGER NOT NULL DEFAULT 0,
    reprompts INTEGER NOT NULL DEFAULT 0,
    intents_json TEXT NOT NULL DEFAULT '[]',
    hangup_cause TEXT NOT NULL DEFAULT '',
    recording_path TEXT NOT NULL DEFAULT '',
    recording_error TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL DEFAULT 0.0,
    answered_at REAL NOT NULL DEFAULT 0.0,
    ended_at REAL NOT NULL DEFAULT 0.0,
    created_at REAL NOT NULL DEFAULT (strftime('%s','now')),
    FOREIGN KEY (deal_id) REFERENCES deals(id)
);

CREATE TABLE IF NOT EXISTS deals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bitrix_deal_id TEXT,
    contact_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'call',
    status TEXT NOT NULL DEFAULT 'new',
    scenario TEXT NOT NULL DEFAULT 'cold_call',
    last_call_id TEXT,
    last_call_outcome TEXT NOT NULL DEFAULT '',
    callback_at REAL,
    appointment_at REAL,
    notes TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT (strftime('%s','now')),
    updated_at REAL NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS crm_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_uuid TEXT NOT NULL REFERENCES calls(call_id),
    operation TEXT NOT NULL CHECK(operation IN ('comment','stage')),
    local_deal_id INTEGER NOT NULL REFERENCES deals(id),
    bitrix_deal_id TEXT NOT NULL,
    portal TEXT NOT NULL,
    phone TEXT NOT NULL,
    payload TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','sending','confirmed','unknown')),
    remote_id TEXT,
    reason TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    UNIQUE(session_uuid,operation)
);
CREATE INDEX IF NOT EXISTS idx_crm_outbox_state ON crm_outbox(state,id);

CREATE TABLE IF NOT EXISTS crm_recordings (
    session_uuid TEXT PRIMARY KEY REFERENCES calls(call_id),
    storage_id TEXT NOT NULL, portal TEXT NOT NULL,
    local_deal_id INTEGER NOT NULL REFERENCES deals(id),
    bitrix_deal_id TEXT NOT NULL, phone TEXT NOT NULL,
    name TEXT NOT NULL, size INTEGER NOT NULL CHECK(size>0),
    sha256 TEXT NOT NULL, file_id TEXT, comment_id TEXT,
    phase TEXT NOT NULL CHECK(phase IN ('upload','attach')),
    status TEXT NOT NULL CHECK(status IN ('pending','sending','confirmed','unknown')),
    reason TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deal_id INTEGER,
    channel TEXT NOT NULL DEFAULT 'max',
    direction TEXT NOT NULL DEFAULT 'outbound',
    phone TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    cascade_step INTEGER NOT NULL DEFAULT 0,
    sent_at REAL,
    delivered_at REAL,
    read_at REAL,
    created_at REAL NOT NULL DEFAULT (strftime('%s','now')),
    FOREIGN KEY (deal_id) REFERENCES deals(id)
);

CREATE TABLE IF NOT EXISTS def_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    def_code TEXT UNIQUE NOT NULL,
    operator TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    route TEXT NOT NULL DEFAULT 'max'
);

CREATE INDEX IF NOT EXISTS idx_calls_phone ON calls(phone);
CREATE INDEX IF NOT EXISTS idx_calls_deal_id ON calls(deal_id);
CREATE INDEX IF NOT EXISTS idx_calls_status ON calls(status);
CREATE INDEX IF NOT EXISTS idx_deals_phone ON deals(phone);
CREATE INDEX IF NOT EXISTS idx_deals_bitrix_id ON deals(bitrix_deal_id);
CREATE INDEX IF NOT EXISTS idx_deals_status ON deals(status);
CREATE INDEX IF NOT EXISTS idx_deals_callback ON deals(callback_at);
CREATE INDEX IF NOT EXISTS idx_messages_deal_id ON messages(deal_id);
CREATE INDEX IF NOT EXISTS idx_def_codes_code ON def_codes(def_code);
"""


def init_db(db_path: Optional[str] = None):
    """Initialize the database schema."""
    path = db_path or DB_PATH
    from core.private_storage import private_database
    path = private_database(path, create=True)

    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA_SQL)
        from core.voice_accounting import initialize as initialize_accounting
        initialize_accounting(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(calls)")}
        for name in ("recording_path", "recording_error"):
            if name not in columns:
                conn.execute(f"ALTER TABLE calls ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
        slot_columns = {row[1] for row in conn.execute("PRAGMA table_info(outbound_session)")}
        for name, definition in (
            ("phone", "TEXT NOT NULL DEFAULT ''"), ("scenario", "TEXT NOT NULL DEFAULT ''"),
            ("budget_period", "TEXT"), ("tariff_revision", "TEXT"), ("reserved_micro", "INTEGER"),
        ):
            if name not in slot_columns:
                conn.execute(f"ALTER TABLE outbound_session ADD COLUMN {name} {definition}")
        # Migrate only after recording columns exist; historical rows are never rewritten.
        from .circuit_store import RECORDING_HEALTH_SCHEMA
        conn.execute(RECORDING_HEALTH_SCHEMA)
        conn.execute("""INSERT OR IGNORE INTO recording_health(id,failures,consecutive)
            SELECT 1,
                (SELECT COUNT(*) FROM calls WHERE recording_error<>''),
                (SELECT COUNT(*) FROM calls WHERE recording_error<>'' AND id >
                    COALESCE((SELECT MAX(id) FROM calls WHERE recording_error='' AND recording_path<>''),0))
            """)
        conn.execute("""CREATE TRIGGER IF NOT EXISTS recording_health_after_call
            AFTER INSERT ON calls
            WHEN NEW.recording_error<>'' OR NEW.recording_path<>''
            BEGIN
                UPDATE recording_health SET
                    failures=failures+CASE WHEN NEW.recording_error<>'' THEN 1 ELSE 0 END,
                    consecutive=CASE WHEN NEW.recording_error<>'' THEN consecutive+1 ELSE 0 END
                WHERE id=1;
            END""")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
    logger.info("Database initialized")
