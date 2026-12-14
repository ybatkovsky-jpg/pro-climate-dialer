"""Regression tests for the active YAML-based ScenarioEngine and CallHandler."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from scenarios.base import ScenarioAction
from scenarios.engine import ScenarioEngine
from core.realtime_client import IntentResult
from core.call_handler import CallConfig, CallHandler


@pytest.fixture
def engine():
    return ScenarioEngine()


def evaluate(engine, scenario, intent, turns=1, attempts=0):
    return engine.evaluate(IntentResult(intent=intent, text="test"), turns, attempts,
                           scenario_name=scenario)


def test_load_real_profiles(engine):
    assert {"cold_call", "follow_up", "confirmation"} <= set(engine.list_scenarios())
    assert engine.load("confirmation").config.max_turns == 8
    assert engine.load("cold_call").config.max_turns == 20
    with pytest.raises(KeyError):
        engine.load("invalid")
    with pytest.raises(KeyError):
        evaluate(engine, "invalid", "agree")


def test_scenario_specific_turn_limit(engine):
    assert evaluate(engine, "cold_call", "question", turns=8) is ScenarioAction.CONTINUE
    assert evaluate(engine, "confirmation", "question", turns=8) is ScenarioAction.HANGUP


@pytest.mark.parametrize("scenario", ["cold_call", "follow_up", "confirmation"])
@pytest.mark.parametrize("intent", ["refusal", "not_interested", "cancel", "do_not_contact", "do_not_call"])
def test_clear_refusal_ends_all_profiles(engine, scenario, intent):
    assert evaluate(engine, scenario, intent) is ScenarioAction.HANGUP


@pytest.mark.parametrize("scenario", ["cold_call", "follow_up", "confirmation"])
@pytest.mark.parametrize("intent", ["appointment", "agree", "confirm"])
def test_unconfirmed_agreement_does_not_schedule(engine, scenario, intent):
    assert evaluate(engine, scenario, intent) is ScenarioAction.CONTINUE


@pytest.mark.parametrize("intent", ["callback", "busy", "no_time"])
def test_callback_request_is_not_scheduled(engine, intent):
    assert evaluate(engine, "cold_call", intent) is ScenarioAction.HANGUP


def test_objection_attempt_limit_and_actual_profile(engine):
    assert evaluate(engine, "cold_call", "expensive") is ScenarioAction.PUSH
    assert evaluate(engine, "cold_call", "expensive", attempts=1) is ScenarioAction.CONTINUE
    assert evaluate(engine, "confirmation", "expensive") is ScenarioAction.CONTINUE
    assert engine.load("cold_call").build_push_prompt("expensive")
    assert engine.load("confirmation").build_push_prompt("expensive") is None


def test_bundled_and_fallback_prompts_are_conservative(engine, tmp_path):
    for instance in (engine, ScenarioEngine(str(tmp_path / "missing"))):
        for name in ("cold_call", "follow_up", "confirmation"):
            scenario = instance.load(name)
            prompt = instance.build_system_prompt(scenario, contact_name="Тест", deal_id="10")
            assert "Тест" in prompt
            assert "ID сделки: 10" in prompt
            assert "автоматический голосовой помощник" in prompt
            assert "Владивосток" not in prompt
            assert "скидка 15%" not in prompt
            assert "до 20%" not in prompt
            assert "до 12 месяцев" not in prompt
            assert "бесплатный замер" not in prompt
            assert "автоматический помощник" in scenario.get_greeting()
            assert scenario.get_reprompt()
            assert scenario.get_farewell()


@pytest.mark.asyncio
async def test_real_call_handler_uses_selected_scenario_and_enum_action(monkeypatch, engine):
    import core.call_handler as handler_module
    monkeypatch.setattr(handler_module, "_get_scenario_engine", lambda: engine)
    call = CallHandler(CallConfig(scenario="confirmation", record=False))
    hangup = AsyncMock()
    monkeypatch.setattr(call, "_initiate_hangup", hangup)
    call.metrics.turns = 8
    await call._handle_intent(IntentResult("question", "test"))
    hangup.assert_awaited_once()
    assert call.metrics.outcome == "turn_limit"


@pytest.mark.asyncio
async def test_real_call_handler_refusal_callback_and_transfer(monkeypatch, engine):
    import core.call_handler as handler_module
    monkeypatch.setattr(handler_module, "_get_scenario_engine", lambda: engine)
    for intent, outcome in (("do_not_contact", "do_not_contact_requested"),
                            ("callback", "callback_requested_unconfirmed"),
                            ("refusal", "refusal")):
        call = CallHandler(CallConfig(scenario="follow_up", record=False))
        hangup = AsyncMock()
        monkeypatch.setattr(call, "_initiate_hangup", hangup)
        await call._handle_intent(IntentResult(intent, "test"))
        hangup.assert_awaited_once()
        assert call.metrics.outcome == outcome
    call = CallHandler(CallConfig(record=False))
    transfer = AsyncMock()
    monkeypatch.setattr(call, "_initiate_transfer", transfer)
    await call._handle_intent(IntentResult("transfer", "test"))
    transfer.assert_awaited_once()


@pytest.mark.asyncio
async def test_real_call_handler_agreement_only_unconfirmed_request(monkeypatch, engine):
    import core.call_handler as handler_module
    monkeypatch.setattr(handler_module, "_get_scenario_engine", lambda: engine)
    call = CallHandler(CallConfig(record=False))
    hangup = AsyncMock()
    monkeypatch.setattr(call, "_initiate_hangup", hangup)
    await call._handle_intent(IntentResult("appointment", "test"))
    assert call.metrics.outcome == "appointment_requested_unconfirmed"
    hangup.assert_not_awaited()
