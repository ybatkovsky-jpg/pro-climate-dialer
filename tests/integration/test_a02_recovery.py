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
