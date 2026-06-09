"""
End-to-end tests for the Pro Climate Dialer.

Tests the complete flow from queue to call to scenario to result to Bitrix24 update,
using mocks for all external services.
"""

import pytest
import pytest_asyncio
import asyncio
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from middleware.classifier import IntentClassifier
from middleware.database import Database
from middleware.models import (
    CallResult,
    CallStatus,
    CallbackRequest,
    DealData,
)
from middleware.queue import CallQueue
from scenarios.base import Scenario, ScenarioState, ScenarioTransition
from scenarios.engine import ScenarioEngine
from middleware.bitrix import BitrixClient, BitrixWebhookHandler
from middleware.models import BitrixToken


# ══════════════════════════════════════════════════════════════════════
#  Fixtures
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
def scenario():
    states = {
        "greeting": ScenarioState(
            name="greeting",
            prompt="Приветствие",
            transitions=[
                ScenarioTransition(intent_tag="удобно", target_state="offer"),
            ],
        ),
        "offer": ScenarioState(
            name="offer",
            prompt="Предложение",
            transitions=[
                ScenarioTransition(intent_tag="интересно", target_state="appointment"),
                ScenarioTransition(intent_tag="отказ", target_state="farewell"),
            ],
        ),
        "appointment": ScenarioState(
            name="appointment",
            prompt="Встреча",
            is_terminal=True,
        ),
        "farewell": ScenarioState(
            name="farewell",
            prompt="Прощание",
            is_terminal=True,
        ),
    }
    return Scenario(
        name="cold_call",
        description="E2E test",
        initial_state="greeting",
        states=states,
    )


@pytest_asyncio.fixture
async def db(tmp_path):
    db_path = str(tmp_path / "e2e_test.db")
    database = Database(db_path=db_path)
    await database.initialize()
    yield database
    await database.close()


@pytest.fixture
def mock_bitrix_client():
    token = BitrixToken(
        access_token="e2e_token",
        refresh_token="e2e_refresh",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        client_id="e2e_id",
        client_secret="e2e_secret",
        portal="e2e.bitrix24.ru",
    )
    client = BitrixClient(
        portal="e2e.bitrix24.ru",
        client_id="e2e_id",
        client_secret="e2e_secret",
        tokens=token,
    )
    client._http = AsyncMock()
    return client


# ══════════════════════════════════════════════════════════════════════
#  Test: complete successful flow
# ══════════════════════════════════════════════════════════════════════

class TestCompleteSuccessfulFlow:
    """E2E: queue → call → scenario → result → Bitrix24 update."""

    @pytest.mark.asyncio
    async def test_full_appointment_flow(self, db, scenario, mock_bitrix_client):
        """
        Simulate a complete successful call flow:
        1. Deal is cached in DB
        2. Call is enqueued
        3. Call is dequeued and started
        4. Scenario runs through to appointment
        5. Call result is saved
        6. Bitrix24 deal stage is updated
        """
        # 1. Cache deal
        deal = DealData(
            deal_id="100",
            title="Кондиционер для офиса",
            stage="NEW",
            contact_phone="79001234567",
            contact_name="Пётр Смирнов",
        )
        await db.save_deal(deal)

        # 2. Enqueue call
        queue = CallQueue(db, max_concurrent=1)
        call_id = await queue.add_call(
            phone="79001234567",
            scenario="cold_call",
            deal_id="100",
            priority=3,
        )
        assert call_id is not None

        # 3. Dequeue and start
        call_request = await queue.get_next_call()
        assert call_request is not None
        assert call_request.phone == "79001234567"
        await queue.mark_call_started(call_id)

        # Verify the call is now active
        assert await queue.get_active_calls() == 1
        assert not await queue.can_start_call()  # limit reached

        # 4. Run scenario
        engine = ScenarioEngine(scenario)
        classifier = IntentClassifier()

        # Turn 1: User is available
        intent1 = classifier.classify("[INTENT:удобно] Да, удобно говорить")
        engine.process_intent(intent1.tag)
        assert engine.current_state == "offer"

        # Turn 2: User is interested
        intent2 = classifier.classify("[INTENT:интересно] Расскажите подробнее")
        engine.process_intent(intent2.tag)
        assert engine.current_state == "appointment"

        # 5. Save call result
        result = CallResult(
            call_id=call_id,
            phone="79001234567",
            scenario="cold_call",
            status=CallStatus.COMPLETED,
            duration_sec=180,
            intents=[intent1.tag, intent2.tag],
            result_state="appointment",
            deal_id="100",
        )
        await queue.mark_call_completed(call_id, result)

        # 6. Verify result saved
        history = await db.get_call_history("79001234567")
        assert len(history) >= 1
        assert history[0]["result_state"] == "appointment"

        # 7. Simulate Bitrix24 deal stage update
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"result": True}
        mock_bitrix_client._http.get = AsyncMock(return_value=mock_response)
        mock_bitrix_client._http.post = AsyncMock(return_value=mock_response)

        updated = await mock_bitrix_client.update_deal_stage(
            deal_id="100",
            stage="WON",
            comment="Назначена встреча по результатам AI-звонка",
        )
        assert updated is True

        # Verify queue is now free
        assert await queue.can_start_call()


# ══════════════════════════════════════════════════════════════════════
#  Test: complete failed flow
# ══════════════════════════════════════════════════════════════════════

class TestCompleteFailedFlow:
    """E2E: queue → call → rejection → result → Bitrix24 comment."""

    @pytest.mark.asyncio
    async def test_full_rejection_flow(self, db, scenario, mock_bitrix_client):
        """
        Simulate a call where the customer refuses:
        1. Call enqueued
        2. Call started
        3. Customer refuses
        4. Result saved as refusal
        5. Bitrix24 comment added
        """
        # 1. Enqueue
        queue = CallQueue(db, max_concurrent=1)
        call_id = await queue.add_call(
            phone="79009999999",
            scenario="cold_call",
            deal_id="200",
        )

        # 2. Start
        await queue.get_next_call()
        await queue.mark_call_started(call_id)

        # 3. Run scenario — customer refuses
        engine = ScenarioEngine(scenario)
        engine.process_intent("удобно")      # → offer
        engine.process_intent("отказ")        # → farewell
        assert engine.current_state == "farewell"

        # 4. Save result
        result = CallResult(
            call_id=call_id,
            phone="79009999999",
            scenario="cold_call",
            status=CallStatus.COMPLETED,
            duration_sec=45,
            intents=["удобно", "отказ"],
            result_state="refusal",
            deal_id="200",
        )
        await queue.mark_call_completed(call_id, result)

        # 5. Verify result
        history = await db.get_call_history("79009999999")
        assert len(history) >= 1
        assert history[0]["result_state"] == "refusal"

        # 6. Add Bitrix24 comment
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"result": True}
        mock_bitrix_client._http.get = AsyncMock(return_value=mock_response)
        mock_bitrix_client._http.post = AsyncMock(return_value=mock_response)

        comment_added = await mock_bitrix_client.add_deal_comment(
            deal_id="200",
            comment="Клиент отказался от предложения по телефону",
        )
        assert comment_added is True
