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
RETRY_INTERVALS = [3600, 86400, 604800]  # 1h, 24h, 7d


class QueueItemStatus(Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SCHEDULED = "scheduled"  # Callback scheduled for later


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
        if circuit_store is not None:
            self._paused_reason = "circuit_not_initialized"

    @property
    def paused(self) -> bool:
        return self._paused_reason is not None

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
    def add(self, item: QueueItem):
        """Add an item to the queue."""
        from .contact_consent import assert_allowed
        assert_allowed(item.phone)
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
                self._queue.remove(item)
                continue
            if item.status != QueueItemStatus.PENDING:
                continue

            # Check scheduled time
            if item.scheduled_at and now < item.scheduled_at:
                continue

            # Check max attempts
            if item.attempt >= MAX_RETRY_ATTEMPTS:
                item.status = QueueItemStatus.FAILED
                continue

            # Found an eligible item
            item.status = QueueItemStatus.IN_PROGRESS
            item.attempt += 1
            self._current_item = item
            self._queue.remove(item)
            return item

        return None

    def mark_completed(self, phone: str, outcome: str):
        """Mark a call as completed."""
        if self._current_item and self._current_item.phone == phone:
            self._current_item.status = QueueItemStatus.COMPLETED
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

    def mark_failed(self, phone: str, reason: str = "", *, retry: bool = True):
        """Mark a call as failed."""
        if self._current_item and self._current_item.phone == phone:
            item = self._current_item
            self._failed_count += 1
            self._last_call_at = time.time()

            # Re-queue with retry if attempts remain
            from .contact_consent import assert_allowed, ContactSuppressed
            if retry:
                try:
                    assert_allowed(phone)
                except ContactSuppressed:
                    retry = False
            if retry and item.attempt < MAX_RETRY_ATTEMPTS:
                retry_item = QueueItem(
                    phone=item.phone,
                    deal_id=item.deal_id,
                    scenario=item.scenario,
                    priority=max(item.priority - 1, 0),  # Lower priority on retry
                    attempt=item.attempt,
                    scheduled_at=time.time() + RETRY_INTERVALS[max(0, min(item.attempt - 1, len(RETRY_INTERVALS) - 1))],
                    status=QueueItemStatus.PENDING,
                    contact_name=item.contact_name,
                    deal_data=item.deal_data,
                )
                self._queue.append(retry_item)
                logger.info("Re-queued %s for retry (attempt %d, next at %s)",
                            phone, item.attempt,
                            time.strftime("%H:%M", time.localtime(retry_item.scheduled_at)))
            else:
                item.status = QueueItemStatus.FAILED
                logger.info("Call marked failed without retry: reason=%s", reason)

            self._current_item = None

    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------
    def schedule_callback(self, phone: str, callback_at: float,
                          deal_id: Optional[int] = None,
                          scenario: str = "follow_up"):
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
        self._queue.append(item)
        self._sort_queue()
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
                continue
            if (item.status == QueueItemStatus.SCHEDULED
                    and item.scheduled_at
                    and item.scheduled_at <= now):
                item.status = QueueItemStatus.PENDING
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
        """Load pending deals from database into the queue."""
        # Load deals that need calling
        from .contact_consent import assert_allowed, ContactSuppressed
        deals = deal_repo.get_by_status(DealStatus.NEW.value)
        for deal in deals:
            try:
                assert_allowed(deal.phone)
            except ContactSuppressed:
                continue
            self.add(QueueItem(
                phone=deal.phone,
                deal_id=deal.id,
                scenario=deal.scenario,
                priority=3,
                contact_name=deal.contact_name,
            ))

        # Load due callbacks
        callbacks = deal_repo.get_due_callbacks()
        for deal in callbacks:
            try:
                assert_allowed(deal.phone)
            except ContactSuppressed:
                continue
            self.schedule_callback(
                phone=deal.phone,
                callback_at=deal.callback_at,
                deal_id=deal.id,
                scenario="follow_up",
            )

        logger.info("Loaded %d deals + %d callbacks from DB", len(deals), len(callbacks))


# Singleton
call_queue = CallQueue(CircuitStore(DB_PATH))
