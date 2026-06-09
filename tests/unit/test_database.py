"""
Unit tests for Database.

Tests cover:
- Table creation
- Enqueue/dequeue
- Call history
- Callbacks
- Metrics
- Deal caching
"""

import os
import pytest
import pytest_asyncio
import asyncio
from datetime import datetime, timezone, timedelta

from middleware.database import Database
from middleware.models import (
    CallResult,
    CallStatus,
    CallbackRequest,
    DealData,
)


# ══════════════════════════════════════════════════════════════════════
#  Fixtures
# ══════════════════════════════════════════════════════════════════════

@pytest_asyncio.fixture
async def db(tmp_path):
    """Create a temporary database for testing."""
    db_path = str(tmp_path / "test_dialer.db")
    database = Database(db_path=db_path)
    await database.initialize()
    yield database
    await database.close()


@pytest.fixture
def sample_deal():
    return DealData(
        deal_id="123",
        title="Test Deal",
        stage="NEW",
        contact_phone="79001234567",
        contact_name="Иван Иванов",
        assigned_by="1",
        custom_fields={"UF_CRM_TEST": "value"},
    )


@pytest.fixture
def sample_callback():
    return CallbackRequest(
        phone="79001234567",
        preferred_time=datetime.now(timezone.utc) + timedelta(hours=1),
        scenario="follow_up",
        deal_id="123",
    )


# ══════════════════════════════════════════════════════════════════════
#  Test: table creation
# ══════════════════════════════════════════════════════════════════════

class TestTableCreation:
    """Tests for database initialization and table creation."""

    @pytest.mark.asyncio
    async def test_initialize_creates_tables(self, db):
        """Database should be initialized with all required tables."""
        assert db._initialized is True
        assert db._db is not None

    @pytest.mark.asyncio
    async def test_double_initialize_is_safe(self, db):
        """Calling initialize() twice should not raise."""
        await db.initialize()
        assert db._initialized is True

    @pytest.mark.asyncio
    async def test_db_file_exists(self, tmp_path):
        """Database file should exist after initialization."""
        db_path = str(tmp_path / "test_exists.db")
        database = Database(db_path=db_path)
        await database.initialize()
        assert os.path.exists(db_path)
        await database.close()


# ══════════════════════════════════════════════════════════════════════
#  Test: enqueue/dequeue
# ══════════════════════════════════════════════════════════════════════

class TestEnqueueDequeue:
    """Tests for call queue operations."""

    @pytest.mark.asyncio
    async def test_enqueue_returns_call_id(self, db):
        call_id = await db.enqueue_call("79001234567", scenario="cold_call")
        assert call_id is not None
        assert isinstance(call_id, str)

    @pytest.mark.asyncio
    async def test_dequeue_returns_call(self, db):
        call_id = await db.enqueue_call("79001234567", scenario="cold_call")
        call = await db.dequeue_call()
        assert call is not None
        assert call.phone == "79001234567"
        assert call.scenario_name == "cold_call"

    @pytest.mark.asyncio
    async def test_dequeue_empty_returns_none(self, db):
        call = await db.dequeue_call()
        assert call is None

    @pytest.mark.asyncio
    async def test_priority_ordering(self, db):
        """Lower priority number = higher priority = dequeued first."""
        await db.enqueue_call("79001111111", priority=5)
        await db.enqueue_call("79002222222", priority=1)
        await db.enqueue_call("79003333333", priority=3)

        call = await db.dequeue_call()
        assert call.phone == "79002222222"  # priority 1

    @pytest.mark.asyncio
    async def test_update_call_status(self, db):
        call_id = await db.enqueue_call("79001234567")
        updated = await db.update_call_status(call_id, "ringing")
        assert updated is True

        call = await db.get_call(call_id)
        assert call["status"] == "ringing"

    @pytest.mark.asyncio
    async def test_get_queue_size(self, db):
        await db.enqueue_call("79001111111")
        await db.enqueue_call("79002222222")
        assert await db.get_queue_size() == 2

    @pytest.mark.asyncio
    async def test_remove_from_queue(self, db):
        call_id = await db.enqueue_call("79001234567")
        removed = await db.remove_from_queue(call_id)
        assert removed is True
        assert await db.get_queue_size() == 0


# ══════════════════════════════════════════════════════════════════════
#  Test: call history
# ══════════════════════════════════════════════════════════════════════

class TestCallHistory:
    """Tests for call history saving and retrieval."""

    @pytest.mark.asyncio
    async def test_save_call_result(self, db):
        result = CallResult(
            call_id="test-call-1",
            phone="79001234567",
            scenario="cold_call",
            status=CallStatus.COMPLETED,
            duration_sec=120,
            intents=["согласен", "подтвердил"],
            result_state="appointment",
            deal_id="123",
        )
        saved = await db.save_call_result(result)
        assert saved is True

    @pytest.mark.asyncio
    async def test_get_call_history(self, db):
        result = CallResult(
            call_id="test-call-2",
            phone="79001234567",
            scenario="cold_call",
            status=CallStatus.COMPLETED,
            duration_sec=60,
            intents=["отказ"],
            result_state="refusal",
        )
        await db.save_call_result(result)

        history = await db.get_call_history("79001234567")
        assert len(history) >= 1
        assert history[0]["phone"] == "79001234567"

    @pytest.mark.asyncio
    async def test_call_history_limit(self, db):
        for i in range(5):
            result = CallResult(
                call_id=f"test-call-limit-{i}",
                phone="79009999999",
                scenario="cold_call",
                status=CallStatus.COMPLETED,
                duration_sec=30,
            )
            await db.save_call_result(result)

        history = await db.get_call_history("79009999999", limit=3)
        assert len(history) == 3


# ══════════════════════════════════════════════════════════════════════
#  Test: callbacks
# ══════════════════════════════════════════════════════════════════════

class TestCallbacks:
    """Tests for callback operations."""

    @pytest.mark.asyncio
    async def test_add_callback(self, db, sample_callback):
        callback_id = await db.add_callback(sample_callback)
        assert callback_id is not None
        assert isinstance(callback_id, int)

    @pytest.mark.asyncio
    async def test_get_pending_callbacks_future(self, db):
        """Callbacks with future preferred_time should not be returned."""
        callback = CallbackRequest(
            phone="79001234567",
            preferred_time=datetime.now(timezone.utc) + timedelta(hours=24),
            scenario="follow_up",
        )
        await db.add_callback(callback)
        pending = await db.get_pending_callbacks()
        # Future callback should not be returned
        assert len(pending) == 0

    @pytest.mark.asyncio
    async def test_get_pending_callbacks_past(self, db):
        """Callbacks with past preferred_time should be returned."""
        callback = CallbackRequest(
            phone="79001234567",
            preferred_time=datetime.now(timezone.utc) - timedelta(hours=1),
            scenario="follow_up",
        )
        await db.add_callback(callback)
        pending = await db.get_pending_callbacks()
        assert len(pending) >= 1


# ══════════════════════════════════════════════════════════════════════
#  Test: deal cache
# ══════════════════════════════════════════════════════════════════════

class TestDealCache:
    """Tests for deal caching operations."""

    @pytest.mark.asyncio
    async def test_save_and_get_deal(self, db, sample_deal):
        saved = await db.save_deal(sample_deal)
        assert saved is True

        deal = await db.get_deal("123")
        assert deal is not None
        assert deal.deal_id == "123"
        assert deal.title == "Test Deal"
        assert deal.contact_phone == "79001234567"

    @pytest.mark.asyncio
    async def test_get_nonexistent_deal(self, db):
        deal = await db.get_deal("nonexistent")
        assert deal is None

    @pytest.mark.asyncio
    async def test_find_deal_by_phone(self, db, sample_deal):
        await db.save_deal(sample_deal)
        deal = await db.find_deal_by_phone("79001234567")
        assert deal is not None
        assert deal.deal_id == "123"


# ══════════════════════════════════════════════════════════════════════
#  Test: metrics
# ══════════════════════════════════════════════════════════════════════

class TestMetrics:
    """Tests for daily metrics computation."""

    @pytest.mark.asyncio
    async def test_daily_metrics_empty(self, db):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        metrics = await db.get_daily_metrics(today)
        assert metrics.total_calls == 0

    @pytest.mark.asyncio
    async def test_daily_metrics_with_calls(self, db):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        result = CallResult(
            call_id="metrics-test-1",
            phone="79001234567",
            scenario="cold_call",
            status=CallStatus.COMPLETED,
            duration_sec=60,
            result_state="appointment",
        )
        await db.save_call_result(result)

        metrics = await db.get_daily_metrics(today)
        assert metrics.total_calls >= 1
