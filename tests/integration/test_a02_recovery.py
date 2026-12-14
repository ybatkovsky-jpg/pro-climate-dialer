"""Transport policy: retry idle connection, never reconstruct active calls."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from core.esl_client import ESLClient
from core.realtime_client import YandexRealtimeClient
from middleware import outbound_session


@pytest.mark.asyncio
async def test_idle_reconnect_is_bounded(monkeypatch):
    client = ESLClient()
    connect = AsyncMock(return_value=False)
    sleep = AsyncMock()
    monkeypatch.setattr(client, "connect", connect)
    monkeypatch.setattr("core.esl_client.asyncio.sleep", sleep)
    assert not await client.reconnect_idle(attempts=4, base_delay=.25, max_delay=.5)
    assert connect.await_count == 4
    assert [c.args[0] for c in sleep.await_args_list] == [.25, .5, .5]


@pytest.mark.asyncio
async def test_restart_with_durable_slot_refuses_reconnect(isolated_repos, monkeypatch):
    uid = str(uuid4())
    outbound_session.claim(uid)
    outbound_session.transition(uid, "acknowledged")
    client = ESLClient()
    client.set_reconciliation_guard(lambda: outbound_session.current() is not None)
    connect = AsyncMock()
    monkeypatch.setattr(client, "connect", connect)
    assert not await client.reconnect_idle()
    connect.assert_not_awaited()
    assert outbound_session.current()["session_uuid"] == uid
    assert not outbound_session.release_completed(uid)


@pytest.mark.asyncio
async def test_realtime_never_reconnects_lost_conversation(monkeypatch):
    client = YandexRealtimeClient()
    connect = AsyncMock()
    monkeypatch.setattr(client, "connect", connect)
    assert not await client.reconnect()
    connect.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,decision,code", [
    ("false", "released", 200),
    ("true", "channel_exists", 409),
    (ConnectionError("offline"), "unavailable", 503),
    ("-ERR false", "unavailable", 503),
])
async def test_reconciliation_three_outcomes(isolated_repos, api_client, monkeypatch, reply, decision, code):
    from middleware import auth
    from middleware.database import get_connection
    from core import call_handler
    monkeypatch.setattr(auth, "API_KEY", "offline-test-key")
    monkeypatch.setattr(call_handler, "_active_handler", None)
    uid = str(uuid4())
    outbound_session.claim(uid)
    outbound_session.transition(uid, "unknown")
    before = outbound_session.current()
    query = AsyncMock(side_effect=reply) if isinstance(reply, Exception) else AsyncMock(return_value=reply)
    monkeypatch.setattr(outbound_session, "query_channel", query)
    response = await api_client.post("/api/call/reconcile/" + uid, headers={"X-API-Key": "offline-test-key"})
    assert response.status_code == code
    result = response.json() if code == 200 else response.json()["detail"]
    assert result["decision"] == decision
    assert result["session_uuid"] == uid
    query.assert_awaited_once_with(uid)
    with get_connection() as db:
        row = db.execute("SELECT * FROM outbound_reconciliation_audit WHERE session_uuid=?", (uid,)).fetchone()
        assert row["decision"] == decision
        assert row["checked_at"] > 0
        assert row["basis"] == result["basis"]
    if decision == "released":
        assert outbound_session.current() is None
        record = isolated_repos.calls.get_by_call_id(uid)
        assert record.outcome == "technical_failure"
        assert record.hangup_cause == "confirmed_absent"
        outbound_session.claim(str(uuid4()))
    else:
        assert outbound_session.current() == before
        with pytest.raises(RuntimeError):
            outbound_session.claim(str(uuid4()))


@pytest.mark.asyncio
async def test_reconciliation_does_not_overwrite_existing_outcome(isolated_repos, monkeypatch):
    from middleware.models import CallRecord
    uid = str(uuid4())
    outbound_session.claim(uid)
    outbound_session.transition(uid, "unknown")
    isolated_repos.calls.create(CallRecord(call_id=uid, phone="79000000011", outcome="appointment"))
    monkeypatch.setattr(outbound_session, "query_channel", AsyncMock(return_value="false"))
    assert (await outbound_session.reconcile(uid))["decision"] == "released"
    assert isolated_repos.calls.get_by_call_id(uid).outcome == "appointment"


@pytest.mark.asyncio
async def test_reconciliation_query_is_exact_read_only_command(monkeypatch):
    from core import legacy_esl
    monkeypatch.setattr("core.esl_client.ESL_PASSWORD", "offline-test-secret")
    from unittest.mock import MagicMock
    client = MagicMock()
    client.connect = AsyncMock()
    client.api = AsyncMock(return_value="false")
    monkeypatch.setattr(legacy_esl, "LegacyESLClient", lambda *a, **k: client)
    uid = str(uuid4())
    assert await outbound_session.query_channel(uid) == "false"
    client.api.assert_awaited_once_with("uuid_exists " + uid)
    client.close.assert_called_once()
