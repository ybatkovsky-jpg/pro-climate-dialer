"""
Call Queue — manages the call queue and scheduling.

Responsibilities:
  - Maintain a queue of phones to call
  - Respect MAX_CONCURRENT_CALLS = 1
  - Handle callback scheduling (time-based re-queue)
  - Process deals from Bitrix24 into the queue
  - Rate limiting (respect calling hours, intervals)
"""

import asyncio
import logging
import os
import time
import sqlite3
from contextlib import closing, contextmanager
from uuid import uuid4
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
from collections import deque

from .database import deal_repo, call_repo
from .models import Deal, CallRecord, DealStatus, DB_PATH
from .circuit_store import CircuitStore

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
MAX_CONCURRENT_CALLS = int(os.getenv("MAX_CONCURRENT_CALLS", "1"))
CALL_INTERVAL_S = float(os.getenv("CALL_INTERVAL_S", "30"))  # Min 30s between calls
CALLING_HOURS_START = int(os.getenv("CALLING_HOURS_START", "9"))   # 9:00
CALLING_HOURS_END = int(os.getenv("CALLING_HOURS_END", "20"))     # 20:00
CALLING_TZ = os.getenv("CALLING_TZ", "Asia/Vladivostok")

# Retry policy
MAX_RETRY_ATTEMPTS = int(os.getenv("MAX_RETRY_ATTEMPTS", "3"))

class QueueRejected(RuntimeError):
    """Explicit admission refusal; no automatic retry."""



class QueueItemStatus(Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SCHEDULED = "scheduled"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"


@dataclass
class QueueItem:
    """An item in the call queue."""
    phone: str
    deal_id: Optional[int] = None
    scenario: str = "cold_call"
    priority: int = 0            # Higher = called first
    attempt: int = 0             # Current attempt number
    scheduled_at: Optional[float] = None  # When to call (None = ASAP)
    status: QueueItemStatus = QueueItemStatus.PENDING
    contact_name: Optional[str] = None
    deal_data: Optional[dict] = None
    added_at: float = field(default_factory=time.time)
    job_id: str = field(default_factory=lambda: str(uuid4()))
    next_allowed_at: float = 0.0
    reason: str = ""


class CallQueue:
    """
    Manages the call queue with priority and scheduling.

    For MVP with 1 concurrent call, this is a simple in-memory queue
    with periodic scheduling. The queue is reloaded from the database
    on startup.
    """

    def __init__(self, circuit_store=None):
        self._queue: deque[QueueItem] = deque()
        self._current_item: Optional[QueueItem] = None
        self._completed_count = 0
        self._failed_count = 0
        self._last_call_at: float = 0.0
        self._running = False
        self._process_task: Optional[asyncio.Task] = None
        self._technical_failures = 0
        self._paused_reason: Optional[str] = None
        self._failure_threshold = 3
        self._recording_failures = 0
        self._consecutive_recording_failures = 0
        self._recording_failure_threshold = 3
        self._recording_storage_error = False
        self._circuit_store = circuit_store
        self._last_rejection = None
        self._attempt_counts = {}
        if circuit_store is not None:
            self._paused_reason = "circuit_not_initialized"

    @property
    def paused(self) -> bool:
        return self._paused_reason is not None

    @property
    def durable(self):
        return self._circuit_store is not None

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self._circuit_store.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _reject(self, reason):
        self._last_rejection = reason
        raise QueueRejected(reason)

    @staticmethod
    def _key(phone):
        from .contact_consent import normalized
        return normalized(phone)

    @staticmethod
    def _attempts(db, key):
        row = db.execute("SELECT attempts FROM outbound_phone_attempts WHERE phone_key=?", (key,)).fetchone()
        return row[0] if row else 0

    def _insert(self, item, confirm_retry):
        from .contact_consent import assert_allowed
        key, now = self._key(item.phone), time.time()
        with self._db() as db:
            assert_allowed(item.phone, db)
            count = self._attempts(db, key)
            if count >= MAX_RETRY_ATTEMPTS:
                self._reject("phone_attempt_limit_reached")
            if count and not confirm_retry:
                self._reject("explicit_retry_confirmation_required")
            if db.execute("SELECT 1 FROM outbound_queue_jobs WHERE phone_key=? AND status IN ('pending','scheduled','in_progress')", (key,)).fetchone():
                self._reject("phone_already_queued")
            item.attempt = count
            item.next_allowed_at = max(now, item.scheduled_at or 0, item.next_allowed_at)
            db.execute("""INSERT INTO outbound_queue_jobs(job_id,phone,phone_key,deal_id,scenario,priority,
                attempt,next_allowed_at,status,contact_name,added_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item.job_id,item.phone,key,item.deal_id,item.scenario,item.priority,count,
                 item.next_allowed_at,item.status.value,item.contact_name,item.added_at,now))

    def _claim(self, item, now):
        from .contact_consent import assert_allowed
        key = self._key(item.phone)
        with self._db() as db:
            assert_allowed(item.phone, db)
            if db.execute("SELECT 1 FROM outbound_session").fetchone():
                self._reject("unresolved_outbound_session")
            if db.execute("SELECT 1 FROM outbound_queue_jobs WHERE status='in_progress'").fetchone():
                self._reject("concurrent_call_limit_reached")
            last = db.execute("SELECT last_call_at FROM outbound_queue_runtime WHERE id=1").fetchone()[0]
            if now-last < CALL_INTERVAL_S:
                self._reject("call_interval_not_elapsed")
            count = self._attempts(db,key)
            if count >= MAX_RETRY_ATTEMPTS:
                self._reject("phone_attempt_limit_reached")
            changed = db.execute("""UPDATE outbound_queue_jobs SET status='in_progress',attempt=?,updated_at=?
                WHERE job_id=? AND status IN ('pending','scheduled') AND next_allowed_at<=?""",
                (count+1,now,item.job_id,now)).rowcount
            if changed != 1:
                self._reject("job_not_available")
            db.execute("INSERT INTO outbound_phone_attempts VALUES(?,?) ON CONFLICT(phone_key) DO UPDATE SET attempts=excluded.attempts", (key,count+1))
            db.execute("UPDATE outbound_queue_runtime SET last_call_at=? WHERE id=1", (now,))
        item.attempt = count+1

    def _finish(self, item, status, reason, *, expected):
        now = time.time()
        if self.durable:
            with self._db() as db:
                changed = db.execute("UPDATE outbound_queue_jobs SET status=?,reason=?,updated_at=? WHERE job_id=? AND status=?",
                    (status.value,reason,now,item.job_id,expected.value)).rowcount
                if changed != 1:
                    self._reject("job_state_conflict")
                if expected == QueueItemStatus.IN_PROGRESS:
                    db.execute("UPDATE outbound_queue_runtime SET last_call_at=? WHERE id=1", (now,))
        item.status, item.reason = status, reason

    def restore_circuit(self):
        if self._circuit_store is None:
            return
        try:
            failures, reason = self._circuit_store.load()
            self._technical_failures = failures
            self._paused_reason = reason or (
                "consecutive_technical_failures" if failures >= self._failure_threshold else None)
        except Exception:
            self._paused_reason = "circuit_storage_unavailable"
            logger.exception("Unable to restore outbound circuit")
        self.restore_recording_health()

    def _persist_circuit(self):
        if self._circuit_store is None:
            return True
        try:
            self._circuit_store.save(self._technical_failures, self._paused_reason)
            return True
        except Exception:
            self._paused_reason = "circuit_storage_unavailable"
            logger.exception("Unable to persist outbound circuit; calling paused")
            return False

    def record_technical_failure(self):
        self._technical_failures += 1
        if self._technical_failures >= self._failure_threshold:
            self._paused_reason = "consecutive_technical_failures"
            logger.error("Outbound calling paused: consecutive technical failures")
        self._persist_circuit()

    def restore_recording_health(self):
        if self._circuit_store is None:
            return
        try:
            self._recording_failures, self._consecutive_recording_failures = self._circuit_store.load_recording()
            self._recording_storage_error = False
        except Exception:
            self._recording_storage_error = True
            logger.exception("Unable to restore recording counters; recording alert degraded")

    def _record_recording_result(self, failed, *, persisted=False):
        previous = self._consecutive_recording_failures
        if failed:
            self._recording_failures += 1
            self._consecutive_recording_failures += 1
        else:
            self._consecutive_recording_failures = 0
        if self._circuit_store is not None:
            try:
                counts = (self._circuit_store.load_recording() if persisted
                          else self._circuit_store.record_recording(failed))
                self._recording_failures, self._consecutive_recording_failures = counts
                self._recording_storage_error = False
            except Exception:
                self._recording_storage_error = True
                logger.exception("Recording counter storage unavailable; outbound circuit unchanged")
        if previous < self._recording_failure_threshold <= self._consecutive_recording_failures:
            logger.error("recording_failure_threshold_reached: consecutive=%d",
                         self._consecutive_recording_failures)

    def record_recording_failure(self, *, persisted=False):
        """Independent recording alert; never changes the outbound circuit."""
        self._record_recording_result(True, persisted=persisted)

    def record_healthy_recording(self, *, persisted=False):
        self._record_recording_result(False, persisted=persisted)

    def record_healthy_call(self):
        if not self.paused and self._technical_failures:
            self._technical_failures = 0
            self._persist_circuit()

    def resume_after_operator_check(self):
        if self._current_item is not None:
            raise RuntimeError("Call still in progress")
        self._technical_failures = 0
        self._paused_reason = None
        if not self._persist_circuit():
            raise RuntimeError("Cannot persist circuit reset")
        logger.info("Outbound calling pause reset by operator")

    # ------------------------------------------------------------------
    # Queue management
    # ------------------------------------------------------------------
    def add(self, item: QueueItem, *, confirm_retry=False):
        """Add an item to the queue."""
        from .contact_consent import assert_allowed
        assert_allowed(item.phone)
        if self.durable:
            self._insert(item, confirm_retry)
        else:
            count = self._attempt_counts.get(self._key(item.phone), 0)
            if count >= MAX_RETRY_ATTEMPTS:
                self._reject("phone_attempt_limit_reached")
            if count and not confirm_retry:
                self._reject("explicit_retry_confirmation_required")
            item.attempt = count
        # Check if phone is already in queue
        for existing in self._queue:
            if existing.phone == item.phone:
                # Update priority if higher
                if item.priority > existing.priority:
                    existing.priority = item.priority
                logger.debug("Phone %s already in queue, updated priority", item.phone)
                return

        self._queue.append(item)
        # Sort by priority (highest first), then by scheduled_at (soonest first)
        self._sort_queue()
        logger.info("Added to queue: %s (priority=%d, scenario=%s)",
                     item.phone, item.priority, item.scenario)

    def add_batch(self, items: list[QueueItem]):
        """Add multiple items to the queue."""
        for item in items:
            self.add(item)

    def remove(self, phone: str) -> bool:
        """Remove an item from the queue by phone number."""
        for i, item in enumerate(self._queue):
            if item.phone == phone:
                self._finish(item, QueueItemStatus.CANCELLED, "operator_cancelled", expected=item.status)
                self._queue.remove(item)
                return True
        return False

    def _sort_queue(self):
        """Sort queue by priority (desc) then scheduled_at (asc)."""
        items = list(self._queue)
        items.sort(key=lambda x: (-x.priority, x.scheduled_at or 0))
        self._queue = deque(items)

    # ------------------------------------------------------------------
    # Queue processing
    # ------------------------------------------------------------------
    def get_next(self) -> Optional[QueueItem]:
        """
        Get the next item to call, respecting:
          - Calling hours
          - Call interval
          - Scheduled time
          - Max attempts
        """
        if self.paused or self._current_item is not None:
            return None
        now = time.time()

        # Check calling hours
        if not self._is_calling_hours():
            logger.debug("Outside calling hours, skipping")
            return None

        # Check call interval
        if now - self._last_call_at < CALL_INTERVAL_S:
            return None

        from .contact_consent import assert_allowed, ContactSuppressed
        for item in list(self._queue):
            try:
                assert_allowed(item.phone)
            except ContactSuppressed:
                self._finish(item, QueueItemStatus.CANCELLED, "contact_suppressed", expected=item.status)
                self._last_rejection = "contact_suppressed"
                self._queue.remove(item)
                continue
            if item.status != QueueItemStatus.PENDING:
                continue

            # Check scheduled time
            if item.scheduled_at and now < item.scheduled_at:
                continue

            # Check max attempts
            if item.attempt >= MAX_RETRY_ATTEMPTS:
                self._finish(item, QueueItemStatus.FAILED, "phone_attempt_limit_reached", expected=item.status)
                self._queue.remove(item)
                continue

            # Found an eligible item
            if self.durable:
                try:
                    self._claim(item, now)
                except QueueRejected:
                    return None
                except ContactSuppressed:
                    self._finish(item, QueueItemStatus.CANCELLED, "contact_suppressed", expected=item.status)
                    self._queue.remove(item)
                    continue
            else:
                item.attempt += 1
                self._attempt_counts[self._key(item.phone)] = item.attempt
            item.status = QueueItemStatus.IN_PROGRESS
            self._current_item = item
            self._queue.remove(item)
            return item

        return None

    def mark_completed(self, phone: str, outcome: str):
        """Mark a call as completed."""
        if self._current_item and self._current_item.phone == phone:
            self._finish(self._current_item, QueueItemStatus.COMPLETED, outcome, expected=QueueItemStatus.IN_PROGRESS)
            self._completed_count += 1
            self._last_call_at = time.time()

            # Update deal status in DB
            if self._current_item.deal_id:
                deal = deal_repo.get_by_id(self._current_item.deal_id)
                if deal:
                    deal.last_call_outcome = outcome
                    if outcome == "appointment":
                        deal.status = DealStatus.APPOINTMENT_SET.value
                    elif outcome == "callback":
                        deal.status = DealStatus.CALLBACK_SCHEDULED.value
                    elif outcome in ("refusal", "no_answer"):
                        deal.status = DealStatus.CLOSED_LOST.value
                    deal_repo.update(deal)

            self._current_item = None

    def mark_failed(self, phone: str, reason: str = "", *, retry: bool = False):
        """Terminal failure, even if a legacy caller requests retry=True."""
        if self._current_item and self._current_item.phone == phone:
            self._finish(self._current_item, QueueItemStatus.FAILED, reason,
                         expected=QueueItemStatus.IN_PROGRESS)
            self._failed_count += 1
            self._last_call_at = time.time()
            self._current_item = None

    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------
    def schedule_callback(self, phone: str, callback_at: float,
                          deal_id: Optional[int] = None,
                          scenario: str = "follow_up", *, confirm_retry=False):
        """Schedule a callback for a specific time."""
        from .contact_consent import assert_allowed
        assert_allowed(phone)
        item = QueueItem(
            phone=phone,
            deal_id=deal_id,
            scenario=scenario,
            priority=5,  # Callbacks get higher priority
            scheduled_at=callback_at,
            status=QueueItemStatus.SCHEDULED,
        )
        self.add(item, confirm_retry=confirm_retry)
        logger.info("Scheduled callback for %s at %s",
                     phone, time.strftime("%Y-%m-%d %H:%M", time.localtime(callback_at)))

    def process_due_callbacks(self) -> list[QueueItem]:
        """Find and activate callbacks that are due."""
        now = time.time()
        due_items = []
        remaining = deque()

        from .contact_consent import assert_allowed, ContactSuppressed
        for item in self._queue:
            try:
                assert_allowed(item.phone)
            except ContactSuppressed:
                self._finish(item, QueueItemStatus.CANCELLED, "contact_suppressed", expected=item.status)
                continue
            if (item.status == QueueItemStatus.SCHEDULED
                    and item.scheduled_at
                    and item.scheduled_at <= now):
                self._finish(item, QueueItemStatus.PENDING, "", expected=QueueItemStatus.SCHEDULED)
                item.scheduled_at = None
                due_items.append(item)
            remaining.append(item)

        self._queue = remaining
        return due_items

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _is_calling_hours(self) -> bool:
        """Check if current time is within calling hours."""
        from datetime import datetime
        import pytz
        try:
            tz = pytz.timezone(CALLING_TZ)
            now = datetime.now(tz)
            return CALLING_HOURS_START <= now.hour < CALLING_HOURS_END
        except ImportError:
            # Fallback if pytz not installed
            now = datetime.now()
            return CALLING_HOURS_START <= now.hour < CALLING_HOURS_END

    @property
    def size(self) -> int:
        return len(self._queue)

    @property
    def current_item(self) -> Optional[QueueItem]:
        return self._current_item

    @property
    def stats(self) -> dict:
        pending = sum(1 for i in self._queue if i.status == QueueItemStatus.PENDING)
        scheduled = sum(1 for i in self._queue if i.status == QueueItemStatus.SCHEDULED)
        return {
            "queue_size": len(self._queue),
            "last_rejection": self._last_rejection,
            "paused": self.paused,
            "paused_reason": self._paused_reason,
            "consecutive_technical_failures": self._technical_failures,
            "recording_failures": self._recording_failures,
            "consecutive_recording_failures": self._consecutive_recording_failures,
            "recording_alert": self._consecutive_recording_failures >= self._recording_failure_threshold,
            "recording_storage_error": self._recording_storage_error,
            "pending": pending,
            "scheduled": scheduled,
            "completed": self._completed_count,
            "failed": self._failed_count,
            "current_call": self._current_item.phone if self._current_item else None,
        }

    def load_from_db(self):
        """Exclusive startup only. Never infer jobs from deal status."""
        if not self.durable:
            return
        with self._db() as db:
            now = time.time()
            interrupted = db.execute("""UPDATE outbound_queue_jobs SET status='interrupted',
                reason='restart_during_call',updated_at=? WHERE status='in_progress'""", (now,)).rowcount
            if interrupted:
                db.execute("UPDATE outbound_queue_runtime SET last_call_at=? WHERE id=1", (now,))
            db.execute("""UPDATE outbound_queue_jobs SET status='cancelled',reason='contact_suppressed',updated_at=?
                WHERE status IN ('pending','scheduled') AND phone_key IN (SELECT phone FROM contact_opt_out)""", (now,))
            self._last_call_at = db.execute("SELECT last_call_at FROM outbound_queue_runtime WHERE id=1").fetchone()[0]
            self._queue = deque(QueueItem(phone=r['phone'],deal_id=r['deal_id'],scenario=r['scenario'],
                priority=r['priority'],attempt=r['attempt'],scheduled_at=r['next_allowed_at'],
                status=QueueItemStatus(r['status']),contact_name=r['contact_name'],added_at=r['added_at'],
                job_id=r['job_id'],next_allowed_at=r['next_allowed_at'],reason=r['reason'])
                for r in db.execute("SELECT * FROM outbound_queue_jobs WHERE status IN ('pending','scheduled')"))
            counts = dict(db.execute("SELECT status,count(*) FROM outbound_queue_jobs GROUP BY status"))
            self._completed_count = counts.get('completed',0)
            self._failed_count = counts.get('failed',0)+counts.get('interrupted',0)
            self._current_item = None
        self._sort_queue()


# Singleton
call_queue = CallQueue(CircuitStore(DB_PATH))
