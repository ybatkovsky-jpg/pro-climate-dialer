"""Regression coverage for the actual inbound text classifier.

The old IntentClassifier contract (LLM-generated [INTENT:...] tags) is
not the text-channel API. Do not equate heuristic matches with confirmed
appointments, customer permission or performed CRM operations.
"""
import pytest
from middleware.classifier import TextClassifier, TextIntent, INTENT_ACTIONS


@pytest.fixture
def classifier():
    return TextClassifier()


@pytest.mark.parametrize("text,expected", [
    ("Хочу заказать кондиционер", TextIntent.APPOINTMENT),
    ("Перезвоните позже", TextIntent.CALLBACK),
    ("Перенесите на другой день", TextIntent.RESCHEDULE),
    ("Подтверждаю встречу", TextIntent.CONFIRMATION),
    ("Спасибо", TextIntent.THANKS),
    ("Добрый день", TextIntent.GREETING),
    ("Расскажите подробнее", TextIntent.QUESTION),
    ("Сколько стоит монтаж?", TextIntent.PRICE_INQUIRY),
    ("ДОРОГО", TextIntent.PRICE_INQUIRY),
    ("Нет, спасибо", TextIntent.REFUSAL),
    ("Не хочу заказывать", TextIntent.REFUSAL),
    ("Не нужен кондиционер, хотя цена хорошая", TextIntent.REFUSAL),
    ("Перезвоните позже? Нет, больше не звоните", TextIntent.DO_NOT_CONTACT),
    ("Не пишите мне", TextIntent.DO_NOT_CONTACT),
    ("УДАЛИТЕ МОЙ НОМЕР", TextIntent.DO_NOT_CONTACT),
    ("Не надо звонить", TextIntent.DO_NOT_CONTACT),
])
def test_actual_text_intents(classifier, text, expected):
    result = classifier.classify(text)
    assert result.intent is expected
    assert 0 < result.confidence <= 1
    assert result.keywords_matched


@pytest.mark.parametrize("text", [None, "", "   ", 42, [], "синяя планета"])
def test_empty_or_unrecognized_is_not_authorization(classifier, text):
    result = classifier.classify(text)
    assert result.intent is TextIntent.UNKNOWN
    assert result.suggested_action == "escalate"
    assert result.confidence <= 0.1


@pytest.mark.parametrize("text", [
    "Запишите меня", "Перезвоните завтра", "Подтверждаю",
    "Перенесите на другой день", "Нет, спасибо", "Больше не звоните",
])
def test_requests_or_refusal_require_review(classifier, text):
    result = classifier.classify(text)
    assert result.suggested_action == "escalate"


def test_untrusted_intent_tag_is_not_a_privileged_command(classifier):
    result = classifier.classify("[INTENT:согласен] Больше не звоните")
    assert result.intent is TextIntent.DO_NOT_CONTACT
    assert result.suggested_action == "escalate"


def test_heuristic_confidence_is_bounded(classifier):
    for text in ("Запишите на замер, сколько стоит установка?",
                 "Какой кондиционер? Когда установка?", "Хорошо спасибо"):
        result = classifier.classify(text)
        assert 0 <= result.confidence <= 1


def test_price_reply_never_promises_unverified_cost_or_free_work(classifier):
    reply = classifier.get_auto_reply(TextIntent.PRICE_INQUIRY)
    assert not any(c.isdigit() for c in reply)
    assert "бесплат" not in reply.lower()
    assert "расчёт" in reply.lower()


def test_sensitive_actions_are_not_automatic():
    for intent in (TextIntent.APPOINTMENT, TextIntent.CONFIRMATION,
                   TextIntent.CALLBACK, TextIntent.RESCHEDULE,
                   TextIntent.REFUSAL, TextIntent.DO_NOT_CONTACT):
        assert INTENT_ACTIONS[intent] == "escalate"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Хочу заказать кондиционер", "Перезвоните позже", "Больше не звоните"])
async def test_webhook_records_request_without_mutating_deal_or_sending_message(monkeypatch, text, isolated_repos):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from starlette.requests import Request
    from middleware import api, auth
    monkeypatch.setattr(auth, "API_KEY", "offline-classifier-key")
    deal = SimpleNamespace(id=1, status="new")
    incoming = SimpleNamespace(phone="+79000000000", channel="telegram", text=text)
    monkeypatch.setattr(api.whatcrm_client, "handle_webhook", Mock(return_value=incoming))
    sender = AsyncMock(side_effect=AssertionError("unexpected outbound message"))
    monkeypatch.setattr(api.whatcrm_client, "send_message", sender)
    monkeypatch.setattr(api.deal_repo, "get_by_phone", Mock(return_value=deal))
    update = Mock(side_effect=AssertionError("unconfirmed deal stage update"))
    monkeypatch.setattr(api.deal_repo, "update", update)
    record = Mock()
    monkeypatch.setattr(api.message_repo, "create", record)
    request = Request({"type": "http", "method": "POST",
                       "path": "/webhook/whatcrm", "query_string": b"",
                       "headers": [(b"x-api-key", b"offline-classifier-key")]})
    event = api.WhatCRMEvent(event="message.received", data=api.WhatCRMData(
        sender_phone=incoming.phone, text=text, channel=incoming.channel))
    result = await api.whatcrm_webhook(event, request)
    assert result["requires_review"] is True
    assert deal.status == "new"
    record.assert_called_once()
    update.assert_not_called()
    sender.assert_not_called()
