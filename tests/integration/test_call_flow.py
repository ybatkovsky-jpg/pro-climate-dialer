"""
Integration tests for call flow.

Tests cover:
- Full call lifecycle (mock FreeSWITCH + mock Yandex)
- Scenario state transitions during call
- Intent routing through middleware
- Call result saving
"""

import pytest
import pytest_asyncio
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from middleware.classifier import IntentClassifier
from middleware.database import Database
from middleware.models import CallResult, CallStatus
from scenarios.base import Scenario, ScenarioState, ScenarioTransition
from scenarios.engine import ScenarioEngine
from humanizer.humanizer import VoiceHumanizer


# ══════════════════════════════════════════════════════════════════════
#  Fixtures
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
def cold_call_scenario():
    """Create a cold call scenario for integration tests."""
    states = {
        "greeting": ScenarioState(
            name="greeting",
            prompt="Приветствие",
            transitions=[
                ScenarioTransition(intent_tag="удобно", target_state="offer"),
                ScenarioTransition(intent_tag="неудобно", target_state="callback"),
            ],
        ),
        "offer": ScenarioState(
            name="offer",
            prompt="Предложение",
            transitions=[
                ScenarioTransition(intent_tag="интересно", target_state="appointment"),
                ScenarioTransition(intent_tag="отказ", target_state="farewell"),
                ScenarioTransition(intent_tag="возражение_цена", target_state="objection"),
            ],
        ),
        "appointment": ScenarioState(
            name="appointment",
            prompt="Назначение встречи",
            is_terminal=True,
        ),
        "callback": ScenarioState(
            name="callback",
            prompt="Перезвонить",
            is_terminal=True,
        ),
        "farewell": ScenarioState(
            name="farewell",
            prompt="Прощание",
            is_terminal=True,
        ),
        "objection": ScenarioState(
            name="objection",
            prompt="Возражение",
            transitions=[
                ScenarioTransition(intent_tag="согласен", target_state="appointment"),
                ScenarioTransition(intent_tag="отказ", target_state="farewell"),
            ],
        ),
    }

    return Scenario(
        name="cold_call",
        description="Integration test scenario",
        initial_state="greeting",
        states=states,
    )


@pytest_asyncio.fixture
async def db(tmp_path):
    db_path = str(tmp_path / "integration_test.db")
    database = Database(db_path=db_path)
    await database.initialize()
    yield database
    await database.close()


# ══════════════════════════════════════════════════════════════════════
#  Test: full call lifecycle
# ══════════════════════════════════════════════════════════════════════

class TestFullCallLifecycle:
    """Test the complete call lifecycle from queue to result."""

    @pytest.mark.asyncio
    async def test_successful_call_lifecycle(self, db, cold_call_scenario):
        """Test: enqueue → start → scenario → complete → save result."""
        # 1. Enqueue a call
        call_id = await db.enqueue_call("79001234567", scenario="cold_call")
        assert call_id is not None

        # 2. Dequeue (simulating dialer picking it up)
        call = await db.dequeue_call()
        assert call is not None
        assert call.phone == "79001234567"

        # 3. Update to ringing
        await db.update_call_status(call_id, "ringing")

        # 4. Run scenario
        engine = ScenarioEngine(cold_call_scenario)
        assert engine.current_state == "greeting"

        # Simulate conversation
        classifier = IntentClassifier()

        # Turn 1: User says it's convenient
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
            duration_sec=120,
            intents=[intent1.tag, intent2.tag],
            result_state="appointment",
        )
        saved = await db.save_call_result(result)
        assert saved is True

        # 6. Verify history
        history = await db.get_call_history("79001234567")
        assert len(history) >= 1
        assert history[0]["result_state"] == "appointment"

    @pytest.mark.asyncio
    async def test_rejected_call_lifecycle(self, db, cold_call_scenario):
        """Test: enqueue → start → rejection → save result."""
        call_id = await db.enqueue_call("79001111111", scenario="cold_call")
        await db.dequeue_call()
        await db.update_call_status(call_id, "ringing")

        engine = ScenarioEngine(cold_call_scenario)
        intent = IntentClassifier().classify("[INTENT:неудобно] Нет, неудобно")
        engine.process_intent(intent.tag)
        assert engine.current_state == "callback"

        result = CallResult(
            call_id=call_id,
            phone="79001111111",
            scenario="cold_call",
            status=CallStatus.COMPLETED,
            duration_sec=30,
            intents=["неудобно"],
            result_state="callback",
        )
        await db.save_call_result(result)

        history = await db.get_call_history("79001111111")
        assert len(history) >= 1


# ══════════════════════════════════════════════════════════════════════
#  Test: scenario state transitions during call
# ══════════════════════════════════════════════════════════════════════

class TestScenarioTransitionsDuringCall:
    """Test scenario engine transitions during a live call."""

    def test_keyword_intent_transitions(self, cold_call_scenario):
        """Test using keyword-based (non-explicit) intent classification."""
        engine = ScenarioEngine(cold_call_scenario)
        classifier = IntentClassifier()

        # Keyword "да" → "согласен", but greeting expects "удобно"
        intent = classifier.classify("Да, удобно")
        assert intent.tag == "согласен"  # keyword match
        # "согласен" doesn't match any transition from greeting
        state = engine.process_intent(intent.tag)
        # Should stay in greeting (no matching transition)
        assert engine.current_state == "greeting"

    def test_explicit_intent_transitions(self, cold_call_scenario):
        """Test using explicit [INTENT:tag] for precise routing."""
        engine = ScenarioEngine(cold_call_scenario)

        engine.process_intent("удобно")
        assert engine.current_state == "offer"

        engine.process_intent("отказ")
        assert engine.current_state == "farewell"


# ══════════════════════════════════════════════════════════════════════
#  Test: intent routing through middleware
# ══════════════════════════════════════════════════════════════════════

class TestIntentRouting:
    """Test intent classification and routing."""

    def test_classify_and_route_explicit(self):
        classifier = IntentClassifier()
        result = classifier.classify("[INTENT:возражение_цена] Это дорого")
        assert result.tag == "возражение_цена"
        assert result.confidence == 1.0

    def test_classify_and_route_keyword(self):
        classifier = IntentClassifier()
        result = classifier.classify("Дорого!")
        assert result.tag == "возражение_цена"
        assert result.confidence == 0.7


# ══════════════════════════════════════════════════════════════════════
#  Test: call result saving
# ══════════════════════════════════════════════════════════════════════

class TestCallResultSaving:
    """Test that call results are correctly saved and retrievable."""

    @pytest.mark.asyncio
    async def test_result_with_intents_saved(self, db):
        result = CallResult(
            call_id="intent-test-1",
            phone="79001234567",
            scenario="cold_call",
            status=CallStatus.COMPLETED,
            duration_sec=90,
            intents=["удобно", "интересно", "подтвердил"],
            result_state="appointment",
        )
        await db.save_call_result(result)
        history = await db.get_call_history("79001234567")
        assert len(history) >= 1
        assert isinstance(history[0]["intents"], list)
        assert "удобно" in history[0]["intents"]

    @pytest.mark.asyncio
    async def test_failed_call_result(self, db):
        result = CallResult(
            call_id="failed-test-1",
            phone="79009999999",
            scenario="cold_call",
            status=CallStatus.NO_ANSWER,
            duration_sec=0,
            intents=[],
            result_state="",
        )
        saved = await db.save_call_result(result)
        assert saved is True
