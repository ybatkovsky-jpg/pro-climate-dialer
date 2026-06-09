"""
Pytest fixtures for the Pro Climate Dialer test suite.

Provides:
- Mock database (in-memory SQLite)
- Mock ESL client
- Mock Realtime client
- Mock WhatCRM client
- Test scenario configs
- Sample call data
"""

import os
import pytest
import asyncio
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from middleware.database import CallRepository, DealRepository, MessageRepository, DEFCodeRepository, get_connection
from middleware.models import (
    CallRecord,
    CallRecord,
    CallOutcome,
    CallRecord,
    Deal,
    Deal,
    CallOutcome,
)
# from middleware.auth import AuthManager  # Not available
from scenarios.base import Scenario, ScenarioConfig
# from scenarios.poap import POAPBlock, POAPStep


# ══════════════════════════════════════════════════════════════════════
#  Database fixtures
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
async def mock_db(tmp_path):
    """In-memory SQLite database for testing."""
    db_path = str(tmp_path / "fixture_test.db")
    database = Database(db_path=db_path)
    await database.initialize()
    yield database
    await database.close()


# ══════════════════════════════════════════════════════════════════════
#  Mock ESL client
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
def mock_esl_client():
    """Mock FreeSWITCH ESL client."""
    client = MagicMock()
    client.connect = MagicMock(return_value=True)
    client.send_api = MagicMock(return_value="+OK")
    client.send_bgapi = MagicMock(return_value="+OK")
    client.originated = AsyncMock(return_value={
        "Job-UUID": "test-job-uuid",
        "Response": "+OK",
    })
    client.hangup = MagicMock(return_value=True)
    client.uuid_kill = MagicMock(return_value=True)
    client.connected = True
    return client


# ══════════════════════════════════════════════════════════════════════
#  Mock Yandex Realtime client
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
def mock_realtime_client():
    """Mock Yandex Speech Realtime client."""
    client = AsyncMock()
    client.connect = AsyncMock()
    client.send_text = AsyncMock()
    client.receive_text = AsyncMock(return_value="[INTENT:нейтрально] Привет")
    client.close = AsyncMock()
    client.is_connected = True
    return client


# ══════════════════════════════════════════════════════════════════════
#  Mock WhatCRM client
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
def mock_whatcrm_client():
    """Mock WhatCRM API client."""
    client = AsyncMock()
    client.send_message = AsyncMock(return_value={"message_id": "msg-123"})
    client.receive_webhook = AsyncMock(return_value=MagicMock(
        message_id="msg-456",
        channel="max",
        phone="79001234567",
        text="Да, интересно",
        direction="inbound",
    ))
    client.check_status = AsyncMock(return_value="delivered")
    return client


# ══════════════════════════════════════════════════════════════════════
#  Test scenario configs
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
def test_scenario():
    """A minimal scenario for testing."""
    states = {
        "greeting": ScenarioState(
            name="greeting",
            prompt="Ты — Женя, менеджер Про Климат. Приветствуй клиента.",
            transitions=[
                ScenarioTransition(intent_tag="удобно", target_state="offer"),
                ScenarioTransition(intent_tag="неудобно", target_state="callback"),
                ScenarioTransition(intent_tag="нейтрально", target_state="offer"),
            ],
        ),
        "offer": ScenarioState(
            name="offer",
            prompt="Расскажи о спецпредложении.",
            transitions=[
                ScenarioTransition(intent_tag="интересно", target_state="appointment"),
                ScenarioTransition(intent_tag="отказ", target_state="farewell"),
                ScenarioTransition(intent_tag="возражение_цена", target_state="objection"),
            ],
        ),
        "appointment": ScenarioState(
            name="appointment",
            prompt="Назначь встречу.",
            is_terminal=True,
        ),
        "callback": ScenarioState(
            name="callback",
            prompt="Запиши время перезвона.",
            is_terminal=True,
        ),
        "farewell": ScenarioState(
            name="farewell",
            prompt="Попрощайся.",
            is_terminal=True,
        ),
        "objection": ScenarioState(
            name="objection",
            prompt="Обработай возражение.",
            poap_block=POAPBlock(
                trigger_intent="возражение_цена",
                steps=[
                    POAPStep(name="join", prompt="Присоединись к сомнениям."),
                    POAPStep(name="answer", prompt="Объясни выгоду."),
                    POAPStep(name="argument", prompt="Усиль аргумент."),
                    POAPStep(name="call_to_action", prompt="Один мягкий призыв."),
                ],
                success_intent="согласен",
                failure_intent="отказ",
                retry_intent="нейтрально",
                max_retries=1,
                fallback_state="farewell",
            ),
            transitions=[
                ScenarioTransition(intent_tag="согласен", target_state="appointment"),
                ScenarioTransition(intent_tag="отказ", target_state="farewell"),
            ],
        ),
    }

    return Scenario(
        name="test_cold_call",
        description="Test cold call scenario",
        initial_state="greeting",
        states=states,
        global_transitions=[
            ScenarioTransition(intent_tag="не_звоните", target_state="farewell"),
        ],
    )


@pytest.fixture
def test_poap_scenario():
    """A scenario with ПОАП on the initial state."""
    states = {
        "start": ScenarioState(
            name="start",
            prompt="Начало",
            poap_block=POAPBlock(
                trigger_intent="возражение",
                steps=[
                    POAPStep(name="join", prompt="J"),
                    POAPStep(name="answer", prompt="A"),
                    POAPStep(name="argument", prompt="Ar"),
                    POAPStep(name="call_to_action", prompt="C"),
                ],
                success_intent="согласен",
                failure_intent="отказ",
                retry_intent="нейтрально",
                max_retries=1,
                fallback_state="fail",
            ),
            transitions=[
                ScenarioTransition(intent_tag="согласен", target_state="success"),
                ScenarioTransition(intent_tag="отказ", target_state="fail"),
            ],
        ),
        "success": ScenarioState(name="success", prompt="Успех", is_terminal=True),
        "fail": ScenarioState(name="fail", prompt="Неудача", is_terminal=True),
    }

    return Scenario(
        name="poap_test",
        description="POAP test",
        initial_state="start",
        states=states,
    )


# ══════════════════════════════════════════════════════════════════════
#  Sample call data
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
def sample_call_request():
    return CallRecord(
        phone="79001234567",
        scenario_name="cold_call",
        deal_id="123",
    )


@pytest.fixture
def sample_call_result():
    return CallRecord(
        call_id="test-call-uuid-001",
        phone="79001234567",
        scenario="cold_call",
        status=CallOutcome.COMPLETED,
        duration_sec=120,
        intents=["удобно", "интересно", "подтвердил"],
        result_state="appointment",
        deal_id="123",
    )


@pytest.fixture
def sample_deal():
    return Deal(
        deal_id="123",
        title="Кондиционер для офиса",
        stage="NEW",
        contact_phone="79001234567",
        contact_name="Иван Иванов",
        assigned_by="1",
    )


@pytest.fixture
def sample_callback_request():
    return CallRecord(
        phone="79001234567",
        preferred_time=datetime.now(timezone.utc) + timedelta(hours=2),
        scenario="follow_up",
        deal_id="123",
    )


@pytest.fixture
def sample_intent_tag():
    return CallOutcome(tag="согласен", confidence=1.0, raw_text="[INTENT:согласен] Да, давайте!")


@pytest.fixture
def sample_bitrix_token():
    return Deal(
        access_token="test_access",
        refresh_token="test_refresh",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        client_id="test_client_id",
        client_secret="test_client_secret",
        portal="test.bitrix24.ru",
    )


@pytest.fixture
def auth_manager():
    return AuthManager(api_key="test-api-key-12345")
