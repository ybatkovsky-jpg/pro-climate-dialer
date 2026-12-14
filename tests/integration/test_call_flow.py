"""Offline integration of current voice intents, scenario, queue and repositories."""
import time
from unittest.mock import AsyncMock

import pytest

from core.call_handler import CallConfig, CallHandler, CallState
from core.realtime_client import IntentResult, YandexRealtimeClient
from middleware.classifier import ClassificationResult, TextClassifier, TextIntent
from middleware.models import CallRecord, CallOutcome, Deal, DealStatus
from middleware.queue import CallQueue, QueueItem, QueueItemStatus
from scenarios.base import ScenarioAction
from scenarios.engine import ScenarioEngine


@pytest.fixture
def queue(monkeypatch, isolated_repos):
    queue = CallQueue()
    monkeypatch.setattr(queue, "_is_calling_hours", lambda: True)
    return queue


def voice(tag, text):
    return YandexRealtimeClient._parse_intent(f"[INTENT:{tag}] {text}")


def evaluate(intent, *, turns=1, attempts=0):
    return ScenarioEngine().evaluate(intent, turns, attempts, scenario_name="cold_call")


def save_result(repos, handler, *, status="completed"):
    metrics = handler.metrics
    record = CallRecord(
        call_id=metrics.call_id, phone=metrics.phone, scenario=metrics.scenario,
        deal_id=metrics.deal_id, status=status, outcome=metrics.outcome,
        duration_s=metrics.duration_s, turns=metrics.turns,
        hangup_cause=metrics.hangup_cause,
    )
    record.intents = metrics.intents
    identifier = repos.calls.create(record)
    assert identifier > 0
    return repos.calls.get_by_call_id(metrics.call_id)


class TestFullCallLifecycle:
    @pytest.mark.asyncio
    async def test_successful_call_lifecycle(self, isolated_repos, queue):
        phone = "79001234567"
        deal_id = isolated_repos.deals.create(Deal(phone=phone))
        item = QueueItem(phone=phone, deal_id=deal_id, scenario="cold_call")
        queue.add(item)
        assert queue.size == 1
        assert queue.get_next() is item
        assert item.status is QueueItemStatus.IN_PROGRESS
        assert item.phone == phone
        assert queue.get_next() is None
        handler = CallHandler(CallConfig(phone=phone, deal_id=deal_id, record=False))
        assert handler.state is CallState.IDLE
        await handler._set_state(CallState.RINGING)
        assert handler.state is CallState.RINGING
        await handler._set_state(CallState.ACTIVE)
        first = voice("question", "Да, расскажите")
        second = voice("appointment", "Хочу записаться")
        assert evaluate(first) is ScenarioAction.CONTINUE
        assert evaluate(second) is ScenarioAction.CONTINUE
        for intent in (first, second):
            handler.metrics.turns += 1
            await handler._handle_intent(intent)
            assert handler.state is CallState.ACTIVE
        # Current system intentionally cannot confirm an appointment without an
        # authorized scheduling acknowledgement. Preserve this stricter invariant.
        assert handler.metrics.outcome == "appointment_requested_unconfirmed"
        await handler.handle_hangup_event("NORMAL_CLEARING")
        await handler._cleanup()
        assert handler.state is CallState.COMPLETED
        saved = save_result(isolated_repos, handler)
        assert saved.outcome == "appointment_requested_unconfirmed"
        history = isolated_repos.calls.get_by_phone(phone)
        assert len(history) == 1
        assert history[0].call_id == handler.call_id
        assert history[0].intents == ["question", "appointment"]
        queue.mark_completed(phone, saved.outcome)
        assert queue.current_item is None
        assert item.status is QueueItemStatus.COMPLETED
        deal = isolated_repos.deals.get_by_id(deal_id)
        assert deal.status == DealStatus.NEW.value
        assert deal.appointment_at is None

    @pytest.mark.asyncio
    async def test_rejected_call_lifecycle(self, isolated_repos, queue):
        phone = "79001111111"
        deal_id = isolated_repos.deals.create(Deal(phone=phone))
        item = QueueItem(phone=phone, deal_id=deal_id)
        queue.add(item)
        assert queue.get_next() is item
        handler = CallHandler(CallConfig(phone=phone, deal_id=deal_id, record=False))
        await handler._set_state(CallState.ACTIVE)
        intent = voice("callback", "Перезвоните позже")
        assert evaluate(intent) is ScenarioAction.HANGUP
        await handler._handle_intent(intent)
        assert handler.state is CallState.HANGING_UP
        assert handler.metrics.outcome == "callback_requested_unconfirmed"
        await handler._cleanup()
        saved = save_result(isolated_repos, handler)
        queue.mark_completed(phone, saved.outcome)
        history = isolated_repos.calls.get_by_phone(phone)
        assert len(history) == 1
        assert history[0].outcome == "callback_requested_unconfirmed"
        assert history[0].intents == ["callback"]
        deal = isolated_repos.deals.get_by_id(deal_id)
        assert deal.callback_at is None
        assert deal.status == DealStatus.NEW.value
        assert queue.current_item is None


class TestScenarioTransitionsDuringCall:
    def test_keyword_intent_transitions(self):
        classified = TextClassifier().classify("Да, согласен")
        assert isinstance(classified, ClassificationResult)
        assert classified.intent is TextIntent.CONFIRMATION
        assert classified.confidence == 1.0
        assert classified.suggested_action == "escalate"
        # Text classification and voice tags are distinct contracts. Neither a
        # text agreement nor a voice agreement creates a confirmed appointment.
        result = IntentResult(intent="agree", text="Да, согласен")
        assert evaluate(result) is ScenarioAction.CONTINUE

    def test_explicit_intent_transitions(self):
        question = voice("question", "Расскажите")
        refusal = voice("refusal", "Нет, спасибо")
        assert question.intent == "question"
        assert refusal.intent == "refusal"
        assert evaluate(question) is ScenarioAction.CONTINUE
        assert evaluate(refusal) is ScenarioAction.HANGUP


class TestIntentRouting:
    def test_classify_and_route_explicit(self):
        result = voice("expensive", "Это дорого")
        assert isinstance(result, IntentResult)
        assert result.intent == "expensive"
        assert result.text == "Это дорого"
        assert evaluate(result) is ScenarioAction.PUSH
        assert evaluate(result, attempts=1) is ScenarioAction.CONTINUE
        untagged = YandexRealtimeClient._parse_intent("Это дорого")
        assert untagged.intent == "unknown"
        assert untagged.text == "Это дорого"

    def test_classify_and_route_keyword(self):
        result = TextClassifier().classify("Дорого!")
        assert isinstance(result, ClassificationResult)
        assert result.intent is TextIntent.PRICE_INQUIRY
        assert result.confidence == 1.0
        assert result.keywords_matched == ["дорого"]
        assert result.suggested_action == "auto_reply"


class TestCallResultSaving:
    def test_result_with_intents_saved(self, isolated_repos):
        record = CallRecord(call_id="intent-test-1", phone="79001234567",
                            scenario="cold_call", status="completed",
                            outcome="appointment_requested_unconfirmed", duration_s=90)
        record.intents = ["question", "agree", "appointment"]
        assert isolated_repos.calls.create(record) > 0
        history = isolated_repos.calls.get_by_phone(record.phone)
        assert len(history) == 1
        assert isinstance(history[0].intents, list)
        assert history[0].intents == record.intents
        assert history[0].outcome == record.outcome
        assert history[0].duration_s == 90

    def test_failed_call_result(self, isolated_repos):
        record = CallRecord(call_id="failed-test-1", phone="79009999999",
                            scenario="cold_call", status="failed",
                            outcome=CallOutcome.NO_ANSWER.value, duration_s=0)
        assert isolated_repos.calls.create(record) > 0
        saved = isolated_repos.calls.get_by_call_id(record.call_id)
        assert saved is not None
        assert saved.status == "failed"
        assert saved.outcome == "no_answer"
        assert saved.duration_s == 0
        assert saved.intents == []
