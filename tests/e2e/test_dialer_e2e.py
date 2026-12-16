"""In-process orchestration E2E; external SIP/CRM calls mocked, no media claims."""
import time
from unittest.mock import AsyncMock

import pytest

import middleware.api as api
import middleware.auth as auth
import middleware.queue as queue_module
import core.call_handler as call_module
import core.esl_client as esl_module
from core.esl_client import esl_client
from core.call_handler import CallState
from core.realtime_client import YandexRealtimeClient
from middleware.models import Deal, DealStatus
from middleware.queue import CallQueue, QueueItem, QueueItemStatus


# Explicit synthetic caller for the mocked SIP transport only.
TEST_CALLER_ID = "79000000002"


@pytest.fixture
def harness(monkeypatch, isolated_repos, crm_transport):
    from unittest.mock import MagicMock
    from middleware.database import get_connection
    # HTTP mock now handles the mandatory identity preflight and stage readback.
    stages = {}
    def post(url, **kwargs):
        method = url.rsplit('/',1)[-1]
        payload = kwargs['json']
        if method == 'crm.deal.get':
            remote = payload['id']
            with get_connection() as db:
                row = db.execute('SELECT phone FROM deals WHERE bitrix_deal_id=?',(remote,)).fetchone()
            result = {'ID': remote, 'PHONE': [{'VALUE': row[0]}], 'STAGE_ID': stages.get(remote,'NEW')}
        elif method == 'crm.timeline.comment.add':
            result = 123
        elif method == 'crm.deal.update':
            stages[payload['id']] = payload['fields']['STAGE_ID']
            result = True
        else:
            raise AssertionError(method)
        ctx = MagicMock()
        response = MagicMock(status=200)
        response.json = AsyncMock(return_value={'result': result})
        ctx.__aenter__.return_value = response
        return ctx
    crm_transport.session.post.side_effect = post
    queue = CallQueue()
    monkeypatch.setattr(queue, "_is_calling_hours", lambda: True)
    monkeypatch.setattr(queue_module, "CALL_INTERVAL_S", 0)
    monkeypatch.setattr(api, "call_queue", queue)
    monkeypatch.setattr(api, "bitrix_client", crm_transport.client)
    monkeypatch.setattr(auth, "API_KEY", "offline-test-key")
    # start_call imports CALLER_ID locally from core.esl_client on each request.
    monkeypatch.setattr(esl_module, "CALLER_ID", TEST_CALLER_ID)
    monkeypatch.setenv("CALLER_ID", TEST_CALLER_ID)
    monkeypatch.setattr(call_module, "_active_handler", None)
    async def acknowledged(**kwargs):
        return kwargs["session_uuid"]
    originate = AsyncMock(side_effect=acknowledged)
    monkeypatch.setattr(esl_client, "originate", originate)
    return queue, originate


async def start_simulated_call(api_client, harness, repos, monkeypatch, *, phone, bitrix_id):
    queue, originate = harness
    deal_id = repos.deals.create(Deal(phone=phone, bitrix_deal_id=bitrix_id))
    item = QueueItem(phone=phone, deal_id=deal_id, priority=3)
    queue.add(item)
    assert queue.get_next() is item
    assert item.status is QueueItemStatus.IN_PROGRESS
    assert queue.get_next() is None
    # The release gate is bypassed ONLY inside this mock transport test.
    # A separate test checks that production still rejects outbound requests.
    monkeypatch.setattr(api, "require_verified_media_route", lambda: None)
    response = await api_client.post("/api/call/start", headers={"X-API-Key": "offline-test-key"},
                                    json={"phone": phone, "scenario": "cold_call", "deal_id": deal_id})
    assert response.status_code == 200
    assert response.json()["status"] == "calling"
    assert response.json()["job_id"] == response.json()["call_id"]
    handler = call_module.get_active_handler()
    assert handler is not None
    assert response.json()["call_id"] == handler.call_id
    assert handler.metrics.phone == phone
    assert handler.metrics.deal_id == deal_id
    originate.assert_awaited_once_with(destination=phone, caller_id=TEST_CALLER_ID,
                                      variables={"AI_Call": "1", "AI_Scenario": "cold_call"},
                                      session_uuid=handler.call_id)
    handler.metrics.started_at = time.time()
    handler.metrics.answered_at = handler.metrics.started_at
    await handler._set_state(CallState.ACTIVE)
    return handler, item, deal_id


async def deliver_voice(handler, tag, text):
    intent = YandexRealtimeClient._parse_intent(f"[INTENT:{tag}] {text}")
    handler.metrics.turns += 1
    await handler._handle_intent(intent)


def assert_crm_comment(transport, *, bitrix_id, outcome):
    all_calls = transport.session.post.call_args_list
    calls = [c for c in all_calls if c.args[0].endswith(('crm.timeline.comment.add','crm.deal.update'))]
    assert calls
    assert all_calls[0].args[0].endswith('crm.deal.get')
    assert calls[0].args[0] == "https://test.bitrix24.ru/rest/crm.timeline.comment.add"
    payload = calls[0].kwargs["json"]
    assert payload["auth"] == "offline-access"
    assert payload["fields"]["ENTITY_ID"] == bitrix_id
    assert payload["fields"]["ENTITY_TYPE"] == "deal"
    assert f"Результат: {outcome}" in payload["fields"]["COMMENT"]
    return calls


class TestCompleteSuccessfulFlow:
    @pytest.mark.asyncio
    async def test_full_appointment_flow(self, isolated_repos, api_client, harness, crm_transport, monkeypatch):
        phone = "79001234567"
        queue, _ = harness
        handler, item, deal_id = await start_simulated_call(
            api_client, harness, isolated_repos, monkeypatch, phone=phone, bitrix_id="100"
        )
        await deliver_voice(handler, "question", "Расскажите подробнее")
        assert handler.state is CallState.ACTIVE
        await deliver_voice(handler, "appointment", "Хочу записаться")
        assert handler.state is CallState.ACTIVE
        assert handler.metrics.outcome == "appointment_requested_unconfirmed"
        await handler.handle_hangup_event("NORMAL_CLEARING")
        await handler._cleanup()  # Runs the REAL API on_complete callback.
        assert handler.state is CallState.COMPLETED
        history = isolated_repos.calls.get_by_phone(phone)
        assert len(history) == 1
        record = history[0]
        assert record.call_id == handler.call_id
        assert record.deal_id == deal_id
        assert record.status == "completed"
        assert record.outcome == "appointment_requested_unconfirmed"
        assert record.intents == ["question", "appointment"]
        assert record.turns == 2
        deal = isolated_repos.deals.get_by_id(deal_id)
        assert deal.last_call_id == handler.call_id
        assert deal.last_call_outcome == record.outcome
        # No confirmed meeting means no CRM stage advancement.
        assert deal.status == DealStatus.NEW.value
        assert deal.appointment_at is None
        calls = assert_crm_comment(crm_transport, bitrix_id="100", outcome=record.outcome)
        assert len(calls) == 1
        assert item.status is QueueItemStatus.COMPLETED
        assert queue.current_item is None
        assert call_module.get_active_handler() is None
        next_item = QueueItem(phone="79001234568")
        queue.add(next_item)
        assert queue.get_next() is next_item
        # Cleanup is idempotent and must not deliver the CRM result twice.
        await handler._cleanup()
        assert len(isolated_repos.calls.get_by_phone(phone)) == 1
        assert len(assert_crm_comment(crm_transport, bitrix_id='100', outcome=record.outcome)) == 1


class TestCompleteFailedFlow:
    @pytest.mark.asyncio
    async def test_full_rejection_flow(self, isolated_repos, api_client, harness, crm_transport, monkeypatch):
        phone = "79009999999"
        queue, _ = harness
        handler, item, deal_id = await start_simulated_call(
            api_client, harness, isolated_repos, monkeypatch, phone=phone, bitrix_id="200"
        )
        await deliver_voice(handler, "question", "Слушаю")
        assert handler.state is CallState.ACTIVE
        await deliver_voice(handler, "refusal", "Не интересует")
        assert handler.state is CallState.HANGING_UP
        assert handler.metrics.outcome == "refusal"
        await handler.handle_hangup_event("NORMAL_CLEARING")
        await handler._cleanup()
        assert handler.state is CallState.COMPLETED
        history = isolated_repos.calls.get_by_phone(phone)
        assert len(history) == 1
        assert history[0].call_id == handler.call_id
        assert history[0].outcome == "refusal"
        assert history[0].intents == ["question", "refusal"]
        deal = isolated_repos.deals.get_by_id(deal_id)
        assert deal.last_call_id == handler.call_id
        assert deal.last_call_outcome == "refusal"
        assert deal.status == DealStatus.CLOSED_LOST.value
        calls = assert_crm_comment(crm_transport, bitrix_id="200", outcome="refusal")
        assert len(calls) == 2
        assert calls[1].args[0] == "https://test.bitrix24.ru/rest/crm.deal.update"
        assert calls[1].kwargs["json"] == {
            "id": "200", "fields": {"STAGE_ID": "LOSE"}, "auth": "offline-access"
        }
        assert item.status is QueueItemStatus.COMPLETED
        assert queue.current_item is None
        assert call_module.get_active_handler() is None

    @pytest.mark.asyncio
    async def test_production_media_gate_remains_closed(self, isolated_repos, api_client, harness, crm_transport):
        _, originate = harness
        response = await api_client.post("/api/call/start", headers={"X-API-Key": "offline-test-key"},
                                        json={"phone": "79001234567", "scenario": "cold_call"})
        assert response.status_code == 503
        assert response.json()["detail"] == "Outbound media route not verified"
        originate.assert_not_awaited()
        crm_transport.session.post.assert_not_called()
        assert call_module.get_active_handler() is None
        assert isolated_repos.deals.get_by_phone("79001234567") is None
        assert isolated_repos.calls.get_by_phone("79001234567") == []

    @pytest.mark.asyncio
    async def test_originate_failure_persists_without_advancing_crm(self, isolated_repos, api_client, harness, crm_transport, monkeypatch):
        queue, originate = harness
        phone = "79001234569"
        deal_id = isolated_repos.deals.create(Deal(phone=phone, bitrix_deal_id="300"))
        item = QueueItem(phone=phone, deal_id=deal_id)
        queue.add(item)
        assert queue.get_next() is item
        originate.side_effect = None
        originate.return_value = None
        monkeypatch.setattr(api, "require_verified_media_route", lambda: None)
        response = await api_client.post("/api/call/start", headers={"X-API-Key": "offline-test-key"},
                                        json={"phone": phone, "deal_id": deal_id})
        assert response.status_code == 503
        assert response.json()["detail"] == "Failed to originate call"
        originate.assert_awaited_once()
        history = isolated_repos.calls.get_by_phone(phone)
        assert len(history) == 1
        assert history[0].status == "failed"
        assert history[0].outcome == "technical_failure"
        assert history[0].hangup_cause == "originate_failed"
        deal = isolated_repos.deals.get_by_id(deal_id)
        assert deal.status == DealStatus.NEW.value
        assert deal.last_call_outcome == "technical_failure"
        assert len(assert_crm_comment(crm_transport, bitrix_id="300", outcome="technical_failure")) == 1
        assert queue.current_item is None
        assert item.status is QueueItemStatus.FAILED
        assert queue.size == 0
        assert queue.stats["consecutive_technical_failures"] == 1
        assert call_module.get_active_handler() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,stage,stop_ok", [
    ("appointment", "PREPAYMENT_INVOICE", False),
    ("callback", "NEW", True),
])
async def test_recording_failure_preserves_commercial_result(
    isolated_repos, api_client, harness, crm_transport, monkeypatch, tmp_path,
    outcome, stage, stop_ok,
):
    queue, _ = harness
    phone = "79009999998"
    handler, item, deal_id = await start_simulated_call(
        api_client, harness, isolated_repos, monkeypatch, phone=phone, bitrix_id="400"
    )
    handler.metrics.outcome = outcome
    handler.metrics.turns = 2
    handler._recording_started = True
    handler._session_uuid = "recording-test"
    handler._recording_path = str(tmp_path / "invalid.wav")
    (tmp_path / "invalid.wav").write_bytes(b"not a wav")
    stop = AsyncMock(return_value=stop_ok)
    monkeypatch.setattr(call_module.esl_client, "stop_record", stop)
    await handler.handle_hangup_event("NORMAL_CLEARING")
    await handler._cleanup()
    assert handler.state is CallState.COMPLETED
    assert handler.metrics.outcome == outcome
    assert handler.metrics.recording_error
    assert handler.metrics.diagnostics["recording_error"] == handler.metrics.recording_error
    assert handler.metrics.recording_path == ""
    stop.assert_awaited_once_with("recording-test")
    saved = isolated_repos.calls.get_by_call_id(handler.call_id)
    assert saved.outcome == outcome
    assert saved.status == "completed"
    assert saved.recording_path == ""
    assert saved.recording_error == handler.metrics.recording_error
    assert isolated_repos.deals.get_by_id(deal_id).last_call_outcome == outcome
    calls = assert_crm_comment(crm_transport, bitrix_id="400", outcome=outcome)
    assert len(calls) == 2
    assert "аудиофайл не доставлен" in calls[0].kwargs["json"]["fields"]["COMMENT"]
    assert calls[1].kwargs["json"]["fields"]["STAGE_ID"] == stage
    assert queue.current_item is None
    assert queue.size == 0
    assert item.status is QueueItemStatus.COMPLETED
    assert queue.stats["consecutive_technical_failures"] == 0
    assert queue.stats["recording_failures"] == 1
    assert queue.paused is False
    assert queue.stats["paused_reason"] is None
    original = isolated_repos.calls.get_by_call_id(handler.call_id)
    await handler._cleanup()
    stop.assert_awaited_once_with("recording-test")
    assert isolated_repos.calls.get_by_call_id(handler.call_id) == original
    assert queue.stats["recording_failures"] == 1
    assert queue.size == 0


def test_recording_alert_does_not_pause_or_change_circuit(caplog, isolated_repos):
    queue = CallQueue()
    for _ in range(4):
        queue.record_recording_failure()
    assert queue.stats["recording_failures"] == 4
    assert queue.stats["consecutive_recording_failures"] == 4
    assert queue.stats["recording_alert"] is True
    assert queue.stats["consecutive_technical_failures"] == 0
    assert queue.paused is False
    assert queue.stats["paused_reason"] is None
    assert caplog.text.count("recording_failure_threshold_reached") == 1
    queue.record_healthy_recording()
    assert queue.stats["recording_alert"] is False
    assert queue.stats["recording_failures"] == 4
    for _ in range(3):
        queue.record_technical_failure()
    assert queue.paused
    reason = queue.stats["paused_reason"]
    queue.record_recording_failure()
    assert queue.stats["paused_reason"] == reason


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,outcome,status", [
    ("-ERR USER_BUSY", "busy", 409),
    ("-ERR NO_ANSWER", "no_answer", 409),
    ("-ERR CALL_REJECTED", "rejected", 409),
    ("-ERR +OK", "technical_failure", 503),
    ("+OK", "technical_failure", 503),
    ("+OK 00000000-0000-0000-0000-000000000001", "technical_failure", 503),
])
async def test_real_esl_originate_contract_at_api(
    isolated_repos, api_client, harness, crm_transport, monkeypatch, reply, outcome, status,
):
    from core.esl_client import ESLClient, ESLMessage
    client = ESLClient()
    client._connected = True
    client._authenticated = True
    client._running = True
    msg = ESLMessage()
    msg.body = reply
    send = AsyncMock(return_value=msg)
    monkeypatch.setattr(client, "_send_api", send)
    monkeypatch.setattr(esl_client, "originate", client.originate)
    monkeypatch.setattr(api, "require_verified_media_route", lambda: None)
    phone = "79000000011"
    response = await api_client.post("/api/call/start", headers={"X-API-Key": "offline-test-key"},
                                     json={"phone": phone})
    assert response.status_code == status
    send.assert_awaited_once()
    record, = isolated_repos.calls.get_by_phone(phone)
    assert record.outcome == outcome
    assert record.answered_at == 0
    assert "origination_uuid=" + record.call_id in send.call_args.args[0]
    assert "origination_caller_id_number=" + TEST_CALLER_ID + "," in send.call_args.args[0]
    assert call_module.get_active_handler() is None


@pytest.mark.asyncio
async def test_a02_lost_ack_blocks_new_originate_after_restart(isolated_repos, api_client, harness, monkeypatch):
    from middleware import outbound_session
    _, originate = harness
    originate.side_effect = ConnectionError("lost ack")
    monkeypatch.setattr(api, "require_verified_media_route", lambda: None)
    headers = {"X-API-Key": "offline-test-key"}
    response = await api_client.post("/api/call/start", headers=headers, json={"phone": "79000000011"})
    assert response.status_code == 503
    saved = outbound_session.current()
    assert saved["phase"] == "unknown"
    assert isolated_repos.calls.get_by_call_id(saved["session_uuid"]).outcome == "technical_failure"
    # No in-memory handler survives a process restart; the DB slot does.
    call_module.set_active_handler(None)
    again = await api_client.post("/api/call/start", headers=headers, json={"phone": "79000000012"})
    assert again.status_code == 409
    originate.assert_awaited_once()


@pytest.mark.asyncio
async def test_a02_ack_then_loss_retains_slot(isolated_repos, api_client, harness, monkeypatch):
    from middleware import outbound_session
    handler, item, _ = await start_simulated_call(
        api_client, harness, isolated_repos, monkeypatch, phone="79000000013", bitrix_id="100"
    )
    assert outbound_session.current()["phase"] == "acknowledged"
    handler.metrics.outcome = "technical_failure"
    handler.metrics.hangup_cause = "esl_disconnected"
    await handler._cleanup()
    assert outbound_session.current()["phase"] == "unknown"
    assert isolated_repos.calls.get_by_call_id(handler.call_id).outcome == "technical_failure"
    assert call_module.get_active_handler() is None
    response = await api_client.post("/api/call/start", headers={"X-API-Key": "offline-test-key"},
                                     json={"phone": "79000000014"})
    assert response.status_code == 409
    harness[1].assert_awaited_once()


@pytest.mark.asyncio
async def test_a02_terminal_wins_late_answer_and_ack(isolated_repos, api_client, harness, monkeypatch):
    from middleware import outbound_session
    handler, _, _ = await start_simulated_call(
        api_client, harness, isolated_repos, monkeypatch, phone="79000000015", bitrix_id="100"
    )
    await handler.handle_hangup_event("NORMAL_CLEARING")
    run = AsyncMock()
    monkeypatch.setattr(handler, "_run", run)
    await handler.start(handler.call_id)
    run.assert_not_awaited()
    assert not outbound_session.transition(handler.call_id, "acknowledged")
    assert outbound_session.current()["phase"] == "terminal"
    await handler._cleanup()
    assert outbound_session.current() is None
    assert len(isolated_repos.calls.get_by_phone("79000000015")) == 1


@pytest.mark.asyncio
async def test_a03_two_concurrent_api_starts_one_originate(isolated_repos, api_client, harness, monkeypatch):
    import asyncio
    from middleware import outbound_session
    from middleware.database import get_connection
    _, originate = harness
    monkeypatch.setattr(api, "require_verified_media_route", lambda: None)
    entered, finish = asyncio.Event(), asyncio.Event()
    async def ack(**kwargs):
        entered.set()
        await finish.wait()
        return kwargs["session_uuid"]
    originate.side_effect = ack
    async def start(phone):
        return await api_client.post("/api/call/start", headers={"X-API-Key": "offline-test-key"},
                                     json={"phone": phone})
    async def rival():
        await entered.wait()
        try:
            return await start("79000000022")
        finally:
            finish.set()
    first, second = await asyncio.wait_for(asyncio.gather(start("79000000021"), rival()), 3)
    assert (first.status_code, second.status_code) == (200, 409)
    originate.assert_awaited_once()
    assert outbound_session.current()["session_uuid"] == first.json()["call_id"]
    assert outbound_session.current()["phone"] == "79000000021"
    with get_connection() as db:
        assert db.execute("SELECT COUNT(*) FROM outbound_session").fetchone()[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["database is locked", "disk I/O error"])
async def test_a03_claim_sqlite_failure_no_originate(isolated_repos, api_client, harness, monkeypatch, reason):
    import sqlite3
    from middleware import outbound_session
    monkeypatch.setattr(api, "require_verified_media_route", lambda: None)
    def failed(*args, **kwargs):
        raise sqlite3.OperationalError(reason)
    monkeypatch.setattr(outbound_session, "claim", failed)
    result = await api_client.post("/api/call/start", headers={"X-API-Key": "offline-test-key"},
                                     json={"phone": "79000000023"})
    assert result.status_code == 503
    harness[1].assert_not_awaited()
    assert outbound_session.current() is None
    assert call_module.get_active_handler() is None


@pytest.mark.asyncio
async def test_a03_event_scope_and_duplicate_delivery(isolated_repos, api_client, harness, crm_transport, monkeypatch):
    import asyncio
    from middleware import outbound_session, outbound_events
    from core.esl_client import ESLClient, ESLMessage
    client = ESLClient()
    outbound_events.bind(client)
    monkeypatch.setattr(api, "require_verified_media_route", lambda: None)
    phone = "79000000024"
    deal_id = isolated_repos.deals.create(Deal(phone=phone, bitrix_deal_id="100"))
    response = await api_client.post("/api/call/start", headers={"X-API-Key": "offline-test-key"},
                                     json={"phone": phone, "deal_id": deal_id})
    assert response.status_code == 200
    handler = call_module.get_active_handler()
    original = outbound_session.current()
    run = AsyncMock()
    monkeypatch.setattr(handler, "_run", run)
    def event(name, uid, cause="NORMAL_CLEARING"):
        msg = ESLMessage()
        msg.body = f"Event-Name: {name}\nUnique-ID: {uid}\nCall-Direction: outbound\nvariable_AI_Call: 1\nCaller-Destination-Number: 79000000999\nvariable_AI_Scenario: other\nHangup-Cause: {cause}"
        return msg
    foreign = "00000000-0000-0000-0000-000000000001"
    before = dict(harness[0].stats)
    await client._dispatch_event(event("CHANNEL_ANSWER", foreign))
    await client._dispatch_event(event("CHANNEL_HANGUP", foreign))
    assert outbound_session.current() == original
    assert handler.metrics.answered_at == 0
    assert client.active_call_count == 0
    assert harness[0].stats == before
    assert isolated_repos.calls.get_by_phone(phone) == []
    await asyncio.gather(*(client._dispatch_event(event("CHANNEL_ANSWER", handler.call_id)) for _ in range(2)))
    run.assert_awaited_once()
    assert handler.metrics.phone == phone
    assert handler.metrics.scenario == "cold_call"
    handler.metrics.outcome = "appointment"
    await asyncio.gather(*(client._dispatch_event(event("CHANNEL_HANGUP", handler.call_id)) for _ in range(2)))
    await handler._cleanup()
    saved = isolated_repos.calls.get_by_call_id(handler.call_id)
    assert saved.outcome == "appointment"
    await client._dispatch_event(event("CHANNEL_HANGUP_COMPLETE", handler.call_id, "NETWORK_OUT_OF_ORDER"))
    await handler._cleanup()
    assert isolated_repos.calls.get_by_call_id(handler.call_id) == saved
    assert len(isolated_repos.calls.get_by_phone(phone)) == 1
    assert outbound_session.current() is None
    assert len(assert_crm_comment(crm_transport, bitrix_id="100", outcome="appointment")) == 2


@pytest.mark.asyncio
async def test_a03_budget_snapshot_survives_restart_and_rejects_replacement(isolated_repos, api_client, harness, monkeypatch):
    from middleware import outbound_session
    from core.voice_budget import VoiceBudget
    from middleware.database import get_connection
    budget = VoiceBudget(isolated_repos.path)
    budget.configure_period("approved", 10000000)
    monkeypatch.setattr(outbound_session, "configured_budget", lambda: ("approved", "v1", 5000000))
    monkeypatch.setattr(api, "require_verified_media_route", lambda: None)
    headers = {"X-API-Key": "offline-test-key"}
    response = await api_client.post("/api/call/start", headers=headers, json={"phone": "79000000025"})
    assert response.status_code == 200
    snapshot = outbound_session.current()
    assert (snapshot["phone"], snapshot["scenario"], snapshot["reserved_micro"]) == ("79000000025", "cold_call", 5000000)
    assert snapshot["budget_period"] == "approved" and snapshot["tariff_revision"] == "v1"
    assert budget.summary("approved")["reserved_micro"] == 5000000
    outbound_session.transition(snapshot["session_uuid"], "answered")
    # Process memory disappears; persisted admission remains.
    call_module.set_active_handler(None)
    monkeypatch.setattr(outbound_session, "configured_budget", lambda: ("approved", "v2", 9000000))
    invalid = await api_client.post("/api/call/start", headers=headers,
                                     json={"phone": "79000000026", "budget": 1})
    assert invalid.status_code == 422
    denied = await api_client.post("/api/call/start", headers=headers,
                                     json={"phone": "79000000026", "scenario": "follow_up"})
    assert denied.status_code == 409
    assert outbound_session.current() == dict(snapshot, phase="answered")
    assert budget.summary("approved")["reserved_micro"] == 5000000
    harness[1].assert_awaited_once()
    with get_connection() as db:
        assert db.execute("SELECT COUNT(*) FROM voice_budget_call").fetchone()[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["ENOSPC", "start_not_acknowledged"])
async def test_a05_start_record_failure_is_not_failed_call_or_retry(
    isolated_repos, api_client, harness, crm_transport, monkeypatch, failure,
):
    import asyncio
    import errno
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    queue, originate = harness
    phone = "79000000041"
    handler, item, deal_id = await start_simulated_call(
        api_client, harness, isolated_repos, monkeypatch, phone=phone, bitrix_id="100"
    )
    start = (AsyncMock(side_effect=OSError(errno.ENOSPC, "disk full"))
             if failure == "ENOSPC" else AsyncMock(return_value=False))
    esl = SimpleNamespace(is_connected=True, start_record=start,
                          stop_record=AsyncMock(), hangup=AsyncMock(return_value=True))
    rt = MagicMock()
    rt.is_connected = True
    rt.connect = AsyncMock(return_value=True)
    rt.disconnect = AsyncMock()
    monkeypatch.setattr(call_module, "esl_client", esl)
    monkeypatch.setattr(call_module, "create_realtime_client", lambda: rt)
    task = asyncio.create_task(handler.start(handler.call_id))
    try:
        async with asyncio.timeout(2):
            while not handler.metrics.recording_error:
                await asyncio.sleep(.001)
        assert handler.state == CallState.ACTIVE
        assert handler.metrics.outcome != "technical_failure"
        handler.metrics.outcome = "appointment"
        handler.metrics.turns = 2
        await handler.handle_hangup_event("NORMAL_CLEARING")
        await asyncio.wait_for(task, 2)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    saved = isolated_repos.calls.get_by_call_id(handler.call_id)
    assert saved.status == "completed"
    assert saved.outcome == "appointment"
    assert saved.recording_error == ("start:ENOSPC" if failure == "ENOSPC" else "start:RuntimeError")
    assert saved.recording_path == ""
    start.assert_awaited_once()
    esl.stop_record.assert_not_awaited()
    originate.assert_awaited_once()
    assert item.status == QueueItemStatus.COMPLETED
    assert queue.size == 0
    assert queue.current_item is None
    assert queue.stats["recording_failures"] == 1
    assert queue.stats["consecutive_technical_failures"] == 0
    assert not queue.paused
    calls = assert_crm_comment(crm_transport, bitrix_id="100", outcome="appointment")
    assert len(calls) == 2
    assert "аудиофайл не доставлен" in calls[0].kwargs["json"]["fields"]["COMMENT"]
    await handler._cleanup()
    assert isolated_repos.calls.get_by_call_id(handler.call_id) == saved
    assert queue.stats["recording_failures"] == 1
    originate.assert_awaited_once()


@pytest.mark.asyncio
async def test_a05_recording_path_is_not_crm_file_delivery(
    isolated_repos, api_client, harness, crm_transport, monkeypatch,
):
    phone = "79000000042"
    handler, _, _ = await start_simulated_call(
        api_client, harness, isolated_repos, monkeypatch, phone=phone, bitrix_id="100"
    )
    # A validated local path alone must not trigger upload success claims.
    handler.metrics.recording_path = "/private/recording.wav"
    handler.metrics.outcome = "appointment"
    await handler.handle_hangup_event("NORMAL_CLEARING")
    await handler._cleanup()
    saved = isolated_repos.calls.get_by_call_id(handler.call_id)
    assert saved.recording_path == "/private/recording.wav"
    calls = assert_crm_comment(crm_transport, bitrix_id="100", outcome="appointment")
    assert len(calls) == 2
    assert "/private/recording.wav" not in repr(calls)
    assert "disk.storage.uploadfile" not in repr(calls)
