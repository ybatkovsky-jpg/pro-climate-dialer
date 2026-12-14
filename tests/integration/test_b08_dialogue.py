"""B08: fixed qualification and durable contact suppression; offline only."""
import re
import time
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from core.sales_dialogue import GREETING, QUESTIONS, QualificationDialogue
from core.commercial_sources import CommercialUnavailable
from core.call_handler import CallState
from middleware import api, auth, contact_consent, outbound_session
from middleware.queue import CallQueue, QueueItem
from middleware.database import get_connection


async def answer(dialogue, text):
    spoken = "".join([x.text async for x in dialogue.generate(text)])
    dialogue.on_response_played()
    return spoken


@pytest.mark.asyncio
async def test_fixed_greeting_and_five_questions():
    assert GREETING == "Добрый день! Это автоматический помощник компании Про Климат. Вам удобно сейчас говорить о кондиционировании?"
    assert len(QUESTIONS) == 5
    d = QualificationDialogue()
    d.greeting_played()
    for text, key in zip(("Да", "Кондиционер", "25 метров", "Хабаровск", "Январь"), QUESTIONS):
        spoken = await answer(d, text)
        assert spoken == QUESTIONS[key]
        assert not re.search(r"\d", spoken)
    await answer(d, "Да, разрешаю")
    s = d.snapshot()
    assert s["dialogue_terminal"] and s["contact_consent_observed"]
    assert s["conversation_consent_observed"]
    assert s["outcome"] == "qualified_draft"
    assert not any(s[k] for k in ("application_confirmed", "appointment_booked", "callback_confirmed", "crm_written", "transfer_confirmed"))


@pytest.mark.asyncio
@pytest.mark.parametrize("text,outcome", [("Нет спасибо","declined"),("Не звоните","do_not_contact_requested"),
    ("Удалите номер","do_not_contact_requested"),("Перезвоните завтра","callback_requested_unconfirmed"),
    ("Я занят","unavailable")])
async def test_terminal_scenarios(text,outcome):
    persist = AsyncMock()
    d = QualificationDialogue(persist=persist)
    d.greeting_played()
    await answer(d,text)
    assert d.terminal and d.outcome == outcome
    assert persist.await_args.args[0]["outcome"] == outcome
    assert not d.contact_consent
    assert not d.snapshot()["callback_confirmed"]
    with pytest.raises(RuntimeError, match="terminal"):
        d.decide("Да")


@pytest.mark.asyncio
async def test_objections_bounded():
    d=QualificationDialogue()
    d.greeting_played()
    await answer(d,"Да")
    for _ in range(2):
        await answer(d,"Сколько стоит?")
        assert not d.terminal
    await answer(d,"Сколько стоит?")
    assert d.terminal and d.outcome=="needs_review"


@pytest.mark.asyncio
async def test_specialist_request_and_confirmation_are_distinct():
    d=QualificationDialogue()
    d.greeting_played()
    await answer(d,"Хочу поговорить со специалистом")
    assert d.snapshot()["specialist_requested"] and not d.terminal
    await answer(d,"Да")
    assert d.terminal and d.snapshot()["terminal_reason"]=="specialist_requested"
    assert d.contact_consent and not d.snapshot()["transfer_confirmed"]


@pytest.mark.asyncio
async def test_numeric_claim_only_from_catalog():
    class Catalog:
        async def price_by_sku(self,sku):
            assert sku=="AC-12"
            return {"price":"23567.89"}
    for catalog,expected in [(Catalog(),"23567 рублей 89 копеек"),(None,None)]:
        d=QualificationDialogue(catalog=catalog)
        d.greeting_played()
        await answer(d,"Да")
        text=await answer(d,"Цена модели AC-12?")
        if expected:
            assert expected in text
        else:
            assert not re.search(r"\d",text)
        assert not d.snapshot()["price_confirmed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phrase",["Не звоните","Удалите номер"])
async def test_real_api_opt_out_blocks_queue_and_repeat(isolated_repos,api_client,monkeypatch,phrase):
    from core import call_handler
    from core.esl_client import esl_client
    phone="79000000081"
    queue=CallQueue()
    monkeypatch.setattr(queue,"_is_calling_hours",lambda:True)
    monkeypatch.setattr(api,"call_queue",queue)
    monkeypatch.setattr(auth,"API_KEY","offline-test-key")
    monkeypatch.setattr(api,"require_verified_media_route",lambda:None)
    monkeypatch.setattr(call_handler,"_active_handler",None)
    async def ack(**kw):
        return kw["session_uuid"]
    originate=AsyncMock(side_effect=ack)
    monkeypatch.setattr(esl_client,"originate",originate)
    headers={"X-API-Key":"offline-test-key"}
    response=await api_client.post("/api/call/start",headers=headers,json={"phone":phone})
    assert response.status_code==200
    h=call_handler.get_active_handler()
    await h._set_state(CallState.ACTIVE)
    # Explicit new actions before opt-out; suppression must cancel both.
    queue.add(QueueItem(phone="89000000081"), confirm_retry=True)
    queue.schedule_callback(phone,time.time()-1, confirm_retry=True)
    assert queue.size == 2
    await h._handle_transcript(phrase,True)
    assert h.state==CallState.HANGING_UP
    assert h.metrics.outcome=="do_not_contact_requested"
    with get_connection() as db:
        row=db.execute("SELECT * FROM contact_opt_out").fetchone()
        assert row["phone"]=="+79000000081" and row["session_uuid"]==h.call_id
    await h.handle_hangup_event("NORMAL_CLEARING")
    await h._cleanup()
    assert outbound_session.current() is None
    assert isolated_repos.calls.get_by_call_id(h.call_id).outcome=="do_not_contact_requested"
    assert queue.process_due_callbacks()==[]
    assert queue.get_next() is None
    for route,data in [("/api/call/start",{"phone":phone}),("/api/queue/add",{"phones":["89000000081"]}),
                       ("/api/queue/callback",{"phone":phone}),("/api/message/send",{"phone":phone,"text":"test"})]:
        r=await api_client.post(route,headers=headers,json=data)
        assert r.status_code==409, (route,r.text)
    restarted=CallQueue()
    restarted.load_from_db()
    assert restarted.size==0
    with pytest.raises(contact_consent.ContactSuppressed):
        restarted.add(QueueItem(phone=phone))
    with pytest.raises(contact_consent.ContactSuppressed):
        outbound_session.claim(str(uuid4()),phone=phone,scenario="cold_call")
    originate.assert_awaited_once()
