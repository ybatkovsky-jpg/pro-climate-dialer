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
import math
from datetime import datetime
import pytz
from contextlib import closing, contextmanager
from uuid import uuid4
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
from collections import deque

from .database import deal_repo, call_repo
from .models import Deal, CallRecord, DealStatus, DB_PATH
from .circuit_store import CircuitStore
from core.private_storage import private_database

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
        if self._circuit_store is None:
            return False
        path = getattr(self._circuit_store, "path", None)
        return isinstance(path, (str, os.PathLike))

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(private_database(self._circuit_store.path), timeout=5)) as db, db:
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

    @staticmethod
    def _window(ts):
        """Explicit IANA zone; start inclusive, end exclusive, no host fallback."""
        start, end = CALLING_HOURS_START, CALLING_HOURS_END
        if not (0 <= start < 24 and 0 <= end < 24 and start != end):
            raise QueueRejected("invalid_calling_window")
        try:
            hour = datetime.fromtimestamp(ts, pytz.timezone(CALLING_TZ)).hour
        except (pytz.UnknownTimeZoneError, ValueError, OverflowError) as exc:
            raise QueueRejected("invalid_calling_timezone") from exc
        return start <= hour < end if start < end else hour >= start or hour < end

    @classmethod
    def next_window(cls, ts):
        if cls._window(ts):
            return ts
        # Search UTC minute boundaries: handles skipped/repeated local hours.
        candidate = (math.floor(ts / 60) + 1) * 60
        for _ in range(48 * 60):
            if cls._window(candidate):
                return candidate
            candidate += 60
        raise QueueRejected("calling_window_unavailable")

    def _defer(self, item, at, reason):
        if self.durable:
            with self._db() as db:
                changed = db.execute("""UPDATE outbound_queue_jobs SET status='scheduled',
                    next_allowed_at=?,reason=?,updated_at=? WHERE job_id=? AND status IN ('pending','scheduled')""",
                    (at,reason,time.time(),item.job_id)).rowcount
                if changed != 1:
                    self._reject("job_state_conflict")
        item.status = QueueItemStatus.SCHEDULED
        item.scheduled_at = item.next_allowed_at = at
        item.reason = reason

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
            if not self._is_calling_hours() or item.next_allowed_at > now:
                item.next_allowed_at = self.next_window(item.next_allowed_at)
                item.scheduled_at = item.next_allowed_at
                item.status = QueueItemStatus.SCHEDULED
                item.reason = "outside_calling_hours" if not self._is_calling_hours() else "scheduled"
            db.execute("""INSERT INTO outbound_queue_jobs(job_id,phone,phone_key,deal_id,scenario,priority,
                attempt,next_allowed_at,status,contact_name,reason,added_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item.job_id,item.phone,key,item.deal_id,item.scenario,item.priority,count,
                 item.next_allowed_at,item.status.value,item.contact_name,item.reason,item.added_at,now))

    def _claim(self, item, now):
        from .contact_consent import assert_allowed
        key = self._key(item.phone)
        with self._db() as db:
            from core.rollback_guard import paused
            if paused(self._circuit_store.path):
                self._reject("rollback_admission_paused")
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
                logger.debug("Existing queue item: updated priority")
                return

        self._queue.append(item)
        # Sort by priority (highest first), then by scheduled_at (soonest first)
        self._sort_queue()
        logger.info("Added to queue: priority=%d", item.priority)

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
            self._last_rejection = self._paused_reason or "concurrent_call_limit_reached"
            return None
        now = time.time()

        # Check calling hours
        if not self._is_calling_hours():
            self._last_rejection = "outside_calling_hours"
            for item in self._queue:
                if item.status in (QueueItemStatus.PENDING, QueueItemStatus.SCHEDULED):
                    at = self.next_window(max(now, item.next_allowed_at, item.scheduled_at or 0))
                    self._defer(item, at, self._last_rejection)
            return None
        self.process_due_callbacks()

        # Check call interval
        if now - self._last_call_at < CALL_INTERVAL_S:
            self._last_rejection = "call_interval_not_elapsed"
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
            if now < max(item.scheduled_at or 0, item.next_allowed_at):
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

    def admit_start(self, item, session_uuid, *, confirm_retry=False):
        """Bind a single claimed job before originate. No await before A03 claim.

        A crash between transactions conservatively consumes the attempt; restart
        marks the job interrupted, never redials it. Only one middleware worker.
        """
        from .contact_consent import assert_allowed
        assert_allowed(item.phone)
        now = time.time()
        current = self._current_item
        if current is not None:
            if (self._key(current.phone) != self._key(item.phone)
                    or current.deal_id != item.deal_id or current.scenario != item.scenario):
                self._reject("concurrent_call_limit_reached")
            if not self._is_calling_hours():
                # A preclaimed but unbound job has never reached originate.
                at = self.next_window(now)
                if self.durable:
                    with self._db() as db:
                        if db.execute("SELECT 1 FROM outbound_session").fetchone():
                            self._reject("unresolved_outbound_session")
                        changed = db.execute("""UPDATE outbound_queue_jobs SET status='scheduled',
                            next_allowed_at=?,reason='outside_calling_hours',updated_at=?
                            WHERE job_id=? AND status='in_progress' AND session_uuid IS NULL""",
                            (at,now,current.job_id)).rowcount
                        if changed != 1:
                            self._reject("job_already_bound")
                        db.execute("UPDATE outbound_phone_attempts SET attempts=attempts-1 WHERE phone_key=? AND attempts>0",
                                   (self._key(current.phone),))
                        db.execute("UPDATE outbound_queue_jobs SET attempt=attempt-1 WHERE job_id=? AND attempt>0",
                                   (current.job_id,))
                else:
                    self._attempt_counts[self._key(current.phone)] = max(0,current.attempt-1)
                current.attempt = max(0,current.attempt-1)
                current.status = QueueItemStatus.SCHEDULED
                current.scheduled_at = current.next_allowed_at = at
                current.reason = "outside_calling_hours"
                self._current_item = None
                self._queue.append(current)
                self._sort_queue()
                self._reject("outside_calling_hours")
        else:
            matches = [j for j in self._queue if self._key(j.phone)==self._key(item.phone)]
            if matches:
                current = matches[0]
                if current.deal_id != item.deal_id or current.scenario != item.scenario:
                    self._reject("queued_job_binding_mismatch")
            else:
                current = item
                self.add(current, confirm_retry=confirm_retry)
            # Insertion timestamps the job; refresh the admission clock afterwards.
            now = time.time()
            if not self._is_calling_hours():
                self._defer(current, self.next_window(max(now,current.next_allowed_at,current.scheduled_at or 0)),
                            "outside_calling_hours")
                self._reject("outside_calling_hours")
            if now < max(current.next_allowed_at,current.scheduled_at or 0):
                self._reject("job_not_due")
            if now-self._last_call_at < CALL_INTERVAL_S:
                self._reject("call_interval_not_elapsed")
            if self.durable:
                self._claim(current,now)
            else:
                current.attempt += 1
                self._attempt_counts[self._key(current.phone)] = current.attempt
            current.status = QueueItemStatus.IN_PROGRESS
            self._queue.remove(current)
            self._current_item = current
        if self.durable:
            from .contact_consent import ContactSuppressed
            try:
                with self._db() as db:
                    from core.rollback_guard import paused
                    if paused(self._circuit_store.path):
                        self._reject("rollback_admission_paused")
                    assert_allowed(current.phone,db)
                    changed=db.execute("""UPDATE outbound_queue_jobs SET session_uuid=?,updated_at=?
                        WHERE job_id=? AND status='in_progress' AND session_uuid IS NULL""",
                        (session_uuid,now,current.job_id)).rowcount
                    if changed != 1:
                        self._reject("job_already_bound")
            except ContactSuppressed:
                self.mark_failed(current.phone,"contact_suppressed")
                raise
        return current

    def mark_completed(self, phone: str, outcome: str):
        """Mark a call as completed."""
        if self._current_item and (self._current_item.phone == phone
                or self._key(self._current_item.phone) == self._key(phone)):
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
        if self._current_item and (self._current_item.phone == phone
                or self._key(self._current_item.phone) == self._key(phone)):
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
        logger.info("Scheduled callback")
        return item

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
        return self._window(time.time())

    def crm_health(self):
        """Current unresolved CRM operations, not circuit/recording counters."""
        from .database import get_connection
        try:
            with get_connection(self._circuit_store.path if self.durable else None) as db:
                rows=db.execute("""SELECT state AS status,reason FROM crm_outbox
                    UNION ALL SELECT status,reason FROM crm_recordings""").fetchall()
            reasons={}
            pending=unknown=0
            for status,reason in rows:
                pending += status == "pending"
                unknown += status in ("unknown","sending")
                if status != "confirmed" and (reason or status in ("unknown","sending")):
                    key=reason or "mutation_unconfirmed"
                    reasons[key]=reasons.get(key,0)+1
            return {"pending":pending,"unknown":unknown,"failures":sum(reasons.values()),
                    "reasons":reasons,"alert":bool(reasons),"storage_error":False}
        except (sqlite3.Error, OSError):
            # CRM storage failures must not hide independent circuit status.
            return {"pending":None,"unknown":None,"failures":None,"reasons":{},
                    "alert":True,"storage_error":True}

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
            "next_allowed_at": min((max(i.next_allowed_at,i.scheduled_at or 0) for i in self._queue), default=None),
            "calling_timezone": CALLING_TZ,
            "crm": self.crm_health(),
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
