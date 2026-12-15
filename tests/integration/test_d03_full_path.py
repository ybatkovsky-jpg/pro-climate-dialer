"""D06/D03: full production-path sessions (D01 stand: staging_smoke.run, real
SwitchPeer ESL/PCM and real local HTTP boundary), sequential by design.

D06_SESSIONS=1 (default smoke), 10, 104 for the extended series.
"""
import os
import time
import json
from pathlib import Path

import pytest
import pytest_asyncio

from tests.integration.d01_harness import D01Stand
from tests.integration.test_staging_smoke import environment  # noqa: F401 (fixture)

SESSIONS = int(os.environ.get("D06_SESSIONS", "1"))

@pytest_asyncio.fixture(autouse=True)
async def assert_matrix_cleanup(monkeypatch):
    """Observe every D01 session, not just the successful final peer."""
    import asyncio
    import aiohttp
    from core.freeswitch_media import MediaBridge
    from core.legacy_esl import LegacyESLClient

    baseline = set(asyncio.all_tasks())
    stands, peers, bridges, esl_clients, http_sessions = [], [], [], [], []
    stand_init = D01Stand.__init__
    close_session = D01Stand.close_session
    bridge_init = MediaBridge.__init__
    esl_init = LegacyESLClient.__init__
    http_init = aiohttp.ClientSession.__init__

    def observe_stand(self, *args, **kwargs):
        stand_init(self, *args, **kwargs)
        stands.append(self)

    async def observe_close(self):
        if self.peer is not None:
            peers.append(self.peer)
        await close_session(self)

    def observe_bridge(self, *args, **kwargs):
        bridge_init(self, *args, **kwargs)
        bridges.append(self)

    def observe_esl(self, *args, **kwargs):
        esl_init(self, *args, **kwargs)
        esl_clients.append(self)

    def observe_http(self, *args, **kwargs):
        http_init(self, *args, **kwargs)
        http_sessions.append(self)

    monkeypatch.setattr(D01Stand, "__init__", observe_stand)
    monkeypatch.setattr(D01Stand, "close_session", observe_close)
    monkeypatch.setattr(MediaBridge, "__init__", observe_bridge)
    monkeypatch.setattr(LegacyESLClient, "__init__", observe_esl)
    monkeypatch.setattr(aiohttp.ClientSession, "__init__", observe_http)
    yield

    # No cleanup is performed here: a leaked resource must fail the test.
    current = asyncio.current_task()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 2
    def pending():
        return set(asyncio.all_tasks()) - baseline - {current}
    while pending() and loop.time() < deadline:
        await asyncio.sleep(.01)
    assert not pending(), [repr(task) for task in pending()]
    for stand in stands:
        assert stand._runner is None and stand._esl is None
        if stand.peer is not None:
            assert stand.peer in peers
    for peer in peers:
        assert peer.peer_task is None or peer.peer_task.done()
        assert not peer.handlers and not peer.writers
    for bridge in bridges:
        assert bridge.closed.is_set()
        assert bridge._ws is None or bridge._ws.closed
        assert bridge._runner is None or not bridge._runner.sites
    for client in esl_clients:
        assert client._closed
        assert client._event_task is None or client._event_task.done()
        for connection in (client._command, client._events):
            assert connection is None or connection[1].is_closing()
    assert all(session.closed for session in http_sessions)



@pytest.mark.asyncio
async def test_d03_full_path_sessions(tmp_path, monkeypatch, environment):
    stand = D01Stand(tmp_path, monkeypatch)
    await stand.start()
    completed = 0
    started = time.monotonic()
    try:
        for _ in range(SESSIONS):
            result = await stand.run("success", timeout=25)
            assert len(result) == 9
            assert result["bitrix24_status"] == "confirmed", result
            assert result["termination_cause"] == "NORMAL_CLEARING"
            assert result["turns"] >= 1
            assert result["recording_path"]
            assert result["cost_per_minute_rub"] is None
            assert stand.crm_calls.count("crm.timeline.comment.add") == 1
            assert stand.crm_calls.count("crm.deal.get") == 1
            completed += 1
    finally:
        await stand.stop()
    elapsed = time.monotonic() - started
    assert completed == SESSIONS
    print(f"\nD06 full path: sessions={completed} elapsed_s={elapsed:.2f}")


@pytest.mark.asyncio
@pytest.mark.parametrize("attempts", [2, 5])
async def test_d06_crm_replay_after_full_call(tmp_path, monkeypatch, environment, attempts):
    """Repeated delivery after a confirmed full call must not send another comment."""
    import asyncio
    from core import smoke_crm, voice_accounting
    from core.provider_state_store import ProviderStateStore
    from core.voice_budget import VoiceBudget
    from middleware import bitrix

    stand = D01Stand(tmp_path, monkeypatch)
    await stand.start()
    try:
        result = await stand.run("success", timeout=25)
        uid = stand.peer.uuid
        assert result["bitrix24_status"] == "confirmed"
        assert result["termination_cause"] == "NORMAL_CLEARING"
        assert result["turns"] >= 1
        store = ProviderStateStore(stand.args.state)
        with store.transaction() as st:
            assert st.active is None
        with VoiceBudget(stand.args.state)._transaction() as db:
            before = dict(voice_accounting.status(db, uid))
            assert before["terminal"] == 1
        with store._db() as db:
            outbox = db.execute("SELECT * FROM staging_smoke_outbox").fetchall()
            assert len(outbox) == 1
            assert outbox[0][0] == uid and outbox[0][4] == "confirmed"
            assert outbox[0][5] == "91"
            assert db.execute("SELECT session_id FROM staging_budget_terminal").fetchall() == [(uid,)]
        commands = list(stand.peer.commands)
        crm_calls = list(stand.crm_calls)
        assert sum(c.startswith("originate ") for c in commands) == 1
        assert crm_calls.count("crm.timeline.comment.add") == 1
        assert len(stand.comments) == 1

        async def replay():
            with pytest.raises(RuntimeError, match="already claimed"):
                await smoke_crm.deliver(
                    store, bitrix.Bitrix24Client(), uid, stand.args, os.environ)

        await asyncio.wait_for(asyncio.gather(*(replay() for _ in range(attempts))), 5)
        await asyncio.wait_for(smoke_crm.reconcile(
            store, bitrix.Bitrix24Client(), uid, stand.args, os.environ, "91"), 5)
        assert stand.crm_calls == crm_calls
        assert stand.peer.commands == commands
        assert len(stand.comments) == 1
        with store.transaction() as st:
            assert st.active is None
        with store._db() as db:
            assert db.execute("SELECT * FROM staging_smoke_outbox").fetchall() == outbox
            assert db.execute("SELECT session_id FROM staging_budget_terminal").fetchall() == [(uid,)]
        with VoiceBudget(stand.args.state)._transaction() as db:
            assert dict(voice_accounting.status(db, uid)) == before
        assert stand.peer.peer_task.done()
        assert not stand.peer.handlers
        assert not stand.peer.writers
        assert stand._esl is None
    finally:
        await stand.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("events", [
    ("CHANNEL_ANSWER", "CHANNEL_ANSWER", "CHANNEL_CREATE"),
    ("CHANNEL_CREATE", "CHANNEL_ANSWER", "CHANNEL_CREATE", "CHANNEL_ANSWER"),
])
async def test_d06_duplicate_and_reordered_esl(tmp_path, monkeypatch, environment, events):
    """Inject duplicate answers and late creates at the actual ESL wire boundary."""
    import asyncio
    from core import voice_accounting
    from core.provider_state_store import ProviderStateStore
    from core.voice_budget import VoiceBudget

    stand = D01Stand(tmp_path, monkeypatch)
    await stand.start()
    try:
        await stand.begin()
        peer = stand.peer
        original = peer.event
        injected = []

        async def event(name, extra):
            if name == "CHANNEL_ANSWER":
                for item in events:
                    await original(item, extra if item == name else "")
                    injected.append(item)
            else:
                await original(name, extra)

        monkeypatch.setattr(peer, "event", event)
        from scripts import staging_smoke
        result = await asyncio.wait_for(staging_smoke.run(stand.args), 25)
        assert peer.peer_task is not None
        await asyncio.wait_for(peer.peer_task, 5)
        assert injected == list(events)
        assert result["termination_cause"] == "NORMAL_CLEARING"
        assert result["bitrix24_status"] == "confirmed"
        assert result["turns"] >= 1
        assert sum(c.startswith("originate ") for c in peer.commands) == 1
        assert sum(c.startswith("uuid_audio_stream ") and " start ws://" in c
                   for c in peer.commands) == 1
        assert sum(c.startswith("uuid_record ") and " start " in c
                   for c in peer.commands) == 1
        assert stand.crm_calls.count("crm.timeline.comment.add") == 1
        assert len(stand.comments) == 1
        store = ProviderStateStore(stand.args.state)
        with store.transaction() as st:
            assert st.active is None
        with store._db() as db:
            assert db.execute("SELECT session_id FROM staging_budget_terminal").fetchall() == [(peer.uuid,)]
            assert db.execute("SELECT session_uuid,status FROM staging_smoke_outbox").fetchall() == [(peer.uuid, "confirmed")]
            assert db.execute("SELECT session_id FROM voice_budget_call").fetchall() == [(peer.uuid,)]
        with VoiceBudget(stand.args.state)._transaction() as db:
            assert voice_accounting.status(db, peer.uuid)["terminal"] == 1
    finally:
        await stand.close_session()
        await stand.stop()
    assert peer.peer_task.done()
    assert not peer.handlers and not peer.writers
    assert stand._esl is None


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_event", ["CHANNEL_HANGUP", "CHANNEL_DESTROY"])
async def test_d06_single_terminal_event(tmp_path, monkeypatch, environment, terminal_event):
    """Either terminal event independently confirms the same durable call."""
    import asyncio
    from core.provider_state_store import ProviderStateStore
    from core.voice_budget import VoiceBudget
    from core import voice_accounting
    from scripts import staging_smoke

    stand = D01Stand(tmp_path, monkeypatch)
    await stand.start()
    try:
        await stand.begin()
        peer = stand.peer
        original = peer.event
        delivered = []

        async def event(name, extra):
            if name == "CHANNEL_HANGUP":
                name = terminal_event
                delivered.append(name)
            await original(name, extra)

        monkeypatch.setattr(peer, "event", event)
        result = await asyncio.wait_for(staging_smoke.run(stand.args), 25)
        await asyncio.wait_for(peer.peer_task, 5)
        assert delivered == [terminal_event]
        assert result["termination_cause"] == "NORMAL_CLEARING"
        assert result["bitrix24_status"] == "confirmed"
        assert result["turns"] >= 1
        assert sum(c.startswith("originate ") for c in peer.commands) == 1
        assert stand.crm_calls.count("crm.timeline.comment.add") == 1
        store = ProviderStateStore(stand.args.state)
        with store.transaction() as st:
            assert st.active is None
        with store._db() as db:
            assert db.execute("SELECT session_id FROM staging_budget_terminal").fetchall() == [(peer.uuid,)]
            assert db.execute("SELECT session_uuid,status FROM staging_smoke_outbox").fetchall() == [(peer.uuid, "confirmed")]
        with VoiceBudget(stand.args.state)._transaction() as db:
            assert voice_accounting.status(db, peer.uuid)["terminal"] == 1
    finally:
        await stand.close_session()
        await stand.stop()
    assert peer.peer_task.done()
    assert not peer.handlers and not peer.writers
    assert stand._esl is None


@pytest.mark.asyncio
async def test_d06_missing_all_terminal_events_blocks_redial(tmp_path, monkeypatch, environment):
    """Lost terminal notifications must not turn a kill ACK into proof of hangup."""
    import asyncio
    from core import smoke_crm, voice_accounting
    from core.provider_state_store import ProviderStateStore
    from core.voice_budget import VoiceBudget
    from scripts import staging_smoke

    stand = D01Stand(tmp_path, monkeypatch)
    await stand.start()
    baseline = set(asyncio.all_tasks())
    try:
        await stand.begin()
        peer = stand.peer
        original = peer.event
        dropped = []

        async def event(name, extra):
            if name in ("CHANNEL_HANGUP", "CHANNEL_DESTROY"):
                dropped.append(name)
                return
            await original(name, extra)

        monkeypatch.setattr(peer, "event", event)
        with pytest.raises(staging_smoke.SmokeFailure) as error:
            await asyncio.wait_for(staging_smoke.run(stand.args), 15)
        assert error.value.result["termination_cause"] == "unconfirmed"
        assert error.value.result["bitrix24_status"] == "unconfirmed"
        assert dropped
        assert peer.peer_task is not None
        await asyncio.wait_for(peer.peer_task, 5)
        assert sum(c.startswith("originate ") for c in peer.commands) == 1
        assert not stand.crm_calls and not stand.comments
        uid = peer.uuid
        store = ProviderStateStore(stand.args.state)
        with store.transaction() as st:
            assert st.active is not None and st.active[0] == uid
        with store._db() as db:
            assert db.execute("SELECT session_id FROM voice_budget_call").fetchall() == [(uid,)]
            assert db.execute("SELECT session_id FROM staging_budget_terminal").fetchall() == []
        with VoiceBudget(stand.args.state)._transaction() as db:
            assert voice_accounting.status(db, uid)["terminal"] == 0
        assert VoiceBudget(stand.args.state).summary("test")["reserved_micro"] == 5000000
        assert smoke_crm.state(store, uid) is None
        commands = list(peer.commands)
        # Reopening the same database via a fresh invocation must fail before
        # any new external command, irrespective of the transport cleanup.
        with pytest.raises(staging_smoke.SmokeFailure) as retry:
            await asyncio.wait_for(staging_smoke.run(stand.args), 5)
        assert isinstance(retry.value.__cause__, RuntimeError)
        assert "unreconciled session" in str(retry.value.__cause__)
        assert peer.commands == commands
        assert not stand.crm_calls
        with store.transaction() as st:
            assert st.active is not None and st.active[0] == uid
    finally:
        await stand.close_session()
        await stand.stop()
    assert peer.peer_task.done()
    assert not peer.handlers and not peer.writers
    assert stand._esl is None
    # Cleanup may need a loop iteration for transport callbacks; never cancel
    # leaked application tasks from this assertion.
    deadline = asyncio.get_running_loop().time() + 2
    while set(asyncio.all_tasks()) - baseline and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(.01)
    assert not (set(asyncio.all_tasks()) - baseline)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["stt", "llm", "tts"])
async def test_d06_media_disconnect_during_provider(tmp_path, monkeypatch, environment, phase):
    """Disconnect actual PCM WS while the selected external provider is in flight."""
    import asyncio
    import threading
    import aiohttp
    import numpy as np
    from core import smoke_crm, voice_accounting
    from core.provider_state_store import ProviderStateStore
    from core.voice_budget import VoiceBudget
    from scripts import staging_smoke

    entered = asyncio.Event()
    release_http = asyncio.Event()
    release_native = threading.Event()
    native_finished = threading.Event()
    http_finished = asyncio.Event()
    loop = asyncio.get_running_loop()
    stand = D01Stand(tmp_path, monkeypatch)
    baseline = set(asyncio.all_tasks())
    original_llm, original_tts = stand._llm, stand._tts

    async def hold_http(request):
        await request.json()
        entered.set()
        try:
            await release_http.wait()
            return aiohttp.web.Response(status=503)
        finally:
            http_finished.set()

    async def llm(request):
        if phase == "llm":
            return await hold_http(request)
        return await original_llm(request)

    async def tts(request):
        # The greeting must finish normally; only interrupt the reply.
        if phase == "tts" and any(kind == "llm" for kind, _ in stand.provider_calls):
            return await hold_http(request)
        return await original_tts(request)

    monkeypatch.setattr(stand, "_llm", llm)
    monkeypatch.setattr(stand, "_tts", tts)
    await stand.start()
    try:
        await stand.begin()
        peer = stand.peer
        if phase == "stt":
            forward = stand.native.forward

            def held_forward(samples, state):
                loop.call_soon_threadsafe(entered.set)
                try:
                    if not release_native.wait(10):
                        raise RuntimeError("test native barrier expired")
                    return forward(samples, state)
                finally:
                    native_finished.set()

            monkeypatch.setattr(stand.native, "forward", held_forward)

        disconnected = asyncio.Event()

        async def media(url):
            async with aiohttp.ClientSession() as http, http.ws_connect(
                    url, headers={"Authorization": peer.token}) as ws:
                greeting = await ws.receive(timeout=4)
                assert greeting.type == aiohttp.WSMsgType.BINARY
                peer.played.extend(greeting.data)
                await asyncio.sleep(.2)
                frames = [np.full(160, 4000, dtype="<i2").tobytes()]*6
                if phase != "stt":
                    frames += [bytes(320)]*30
                for frame in frames:
                    await ws.send_bytes(frame)
                    await asyncio.sleep(.01)
                await asyncio.wait_for(entered.wait(), 4)
                assert not release_http.is_set() and not release_native.is_set()
                # Abort the underlying TCP connection rather than simulate a
                # normal hangup or replace the production media receiver.
                ws._response.connection.transport.abort()
                disconnected.set()

        monkeypatch.setattr(peer, "media", media)
        # Withhold switch terminal events to make the fail-closed expectation
        # independent of the race between handler failure and hangup delivery.
        original_event = peer.event
        dropped = []

        async def event(name, extra):
            if name in ("CHANNEL_HANGUP", "CHANNEL_DESTROY"):
                dropped.append(name)
                return
            await original_event(name, extra)

        monkeypatch.setattr(peer, "event", event)
        with pytest.raises(staging_smoke.SmokeFailure) as error:
            await asyncio.wait_for(staging_smoke.run(stand.args), 15)
        assert entered.is_set() and disconnected.is_set()
        assert peer.peer_task is not None
        await asyncio.wait_for(peer.peer_task, 5)
        assert error.value.result["termination_cause"] == "unconfirmed"
        assert error.value.result["bitrix24_status"] == "unconfirmed"
        assert error.value.result["turns"] >= 1
        assert dropped == ["CHANNEL_HANGUP"]
        assert sum(c.startswith("originate ") for c in peer.commands) == 1
        assert sum(c.startswith("uuid_kill ") for c in peer.commands) == 1
        assert not stand.crm_calls and not stand.comments
        uid = peer.uuid
        store = ProviderStateStore(stand.args.state)
        with store.transaction() as st:
            assert st.active is not None and st.active[0] == uid
        with store._db() as db:
            assert db.execute("SELECT session_id FROM voice_budget_call").fetchall() == [(uid,)]
            assert not db.execute("SELECT session_id FROM staging_budget_terminal").fetchall()
        with VoiceBudget(stand.args.state)._transaction() as db:
            assert voice_accounting.status(db, uid)["terminal"] == 0
        assert VoiceBudget(stand.args.state).summary("test")["reserved_micro"] == 5000000
        assert smoke_crm.state(store, uid) is None
        # Native inference cannot be forcibly terminated; release the external
        # test worker only after the actual call orchestration has unwound.
        release_native.set()
        release_http.set()
        if phase == "stt":
            assert await asyncio.to_thread(native_finished.wait, 3)
        else:
            await asyncio.wait_for(http_finished.wait(), 3)
    finally:
        release_native.set()
        release_http.set()
        await stand.close_session()
        await stand.stop()
    assert peer.peer_task.done()
    assert not peer.handlers and not peer.writers
    assert stand._esl is None
    deadline = loop.time() + 2
    while set(asyncio.all_tasks()) - baseline and loop.time() < deadline:
        await asyncio.sleep(.01)
    assert not (set(asyncio.all_tasks()) - baseline)


@pytest.mark.asyncio
async def test_d06_cancel_during_durable_reservation(tmp_path, monkeypatch, environment):
    """Cancellation of the await cannot cancel an already running SQLite worker."""
    import asyncio
    import threading
    from contextlib import contextmanager
    from core import smoke_crm, voice_accounting
    from core.provider_state_store import ProviderStateStore
    from core.voice_budget import VoiceBudget
    from scripts import staging_smoke

    loop = asyncio.get_running_loop()
    baseline = set(asyncio.all_tasks())
    entered = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    reserved = []
    original = ProviderStateStore.transaction

    @contextmanager
    def transaction(store, **kwargs):
        if kwargs.get("budget_hold") is None:
            with original(store, **kwargs) as state:
                yield state
            return
        try:
            with original(store, **kwargs) as state:
                yield state
                assert state.active is not None
                reserved.append(state.active[0])
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(10):
                    raise RuntimeError("reservation barrier expired")
        finally:
            finished.set()

    stand = D01Stand(tmp_path, monkeypatch)
    await stand.start()
    call = None
    try:
        await stand.begin()
        peer = stand.peer
        monkeypatch.setattr(ProviderStateStore, "transaction", transaction)
        call = asyncio.create_task(staging_smoke.run(stand.args))
        await asyncio.wait_for(entered.wait(), 5)
        assert not finished.is_set()
        call.cancel()
        with pytest.raises(staging_smoke.SmokeFailure) as error:
            await asyncio.wait_for(call, 5)
        assert isinstance(error.value.__cause__, asyncio.CancelledError)
        assert error.value.result["termination_cause"] == "unconfirmed"
        assert not any(c.startswith("originate ") for c in peer.commands)
        assert peer.peer_task is None
        release.set()
        assert await asyncio.to_thread(finished.wait, 5)
        assert len(reserved) == 1
        uid = reserved[0]
        store = ProviderStateStore(stand.args.state)
        with store.transaction() as st:
            assert st.active is not None and st.active[0] == uid
        with store._db() as db:
            assert db.execute("SELECT session_id FROM voice_budget_call").fetchall() == [(uid,)]
            assert not db.execute("SELECT session_id FROM staging_budget_terminal").fetchall()
        with VoiceBudget(stand.args.state)._transaction() as db:
            assert voice_accounting.status(db, uid)["terminal"] == 0
        assert VoiceBudget(stand.args.state).summary("test")["reserved_micro"] == 5000000
        assert smoke_crm.state(store, uid) is None
        assert not stand.crm_calls and not stand.provider_calls
        commands = list(peer.commands)
        with pytest.raises(staging_smoke.SmokeFailure) as retry:
            await asyncio.wait_for(staging_smoke.run(stand.args), 5)
        assert "unreconciled session" in str(retry.value.__cause__)
        assert peer.commands == commands
        assert not stand.crm_calls
    finally:
        release.set()
        if call is not None and not call.done():
            call.cancel()
            await asyncio.gather(call, return_exceptions=True)
        await stand.close_session()
        await stand.stop()
    assert not peer.handlers and not peer.writers
    assert peer.peer_task is None and stand._esl is None
    deadline = loop.time() + 2
    while set(asyncio.all_tasks()) - baseline and loop.time() < deadline:
        await asyncio.sleep(.01)
    assert not (set(asyncio.all_tasks()) - baseline)


@pytest.mark.asyncio
async def test_d06_slot_exhaustion_and_reuse(tmp_path, monkeypatch, environment):
    """Two competing invocations share one durable DB; reuse only after terminal evidence."""
    import asyncio
    from core import voice_accounting
    from core.provider_state_store import ProviderStateStore
    from core.voice_budget import VoiceBudget
    from scripts import staging_smoke
    from tests.integration.test_d01_smoke import NativeModel, SwitchPeer

    stand = D01Stand(tmp_path, monkeypatch)
    await stand.start()
    first = None
    entered = asyncio.Event()
    release = asyncio.Event()
    try:
        await stand.begin()
        peer = stand.peer
        original = peer.event

        async def event(name, extra):
            if name == "CHANNEL_ANSWER":
                entered.set()
                await release.wait()
            await original(name, extra)

        monkeypatch.setattr(peer, "event", event)
        first = asyncio.create_task(staging_smoke.run(stand.args))
        await asyncio.wait_for(entered.wait(), 5)
        uid = peer.uuid
        store = ProviderStateStore(stand.args.state)
        with store.transaction() as st:
            assert st.active is not None and st.active[0] == uid
        commands = list(peer.commands)
        assert sum(c.startswith("originate ") for c in commands) == 1
        with pytest.raises(staging_smoke.SmokeFailure) as error:
            await asyncio.wait_for(staging_smoke.run(stand.args), 5)
        assert "unreconciled session" in str(error.value.__cause__)
        assert peer.commands == commands
        assert not stand.crm_calls and not stand.provider_calls
        assert VoiceBudget(stand.args.state).summary("test")["reserved_micro"] == 5000000
        with store._db() as db:
            assert db.execute("SELECT session_id FROM voice_budget_call").fetchall() == [(uid,)]
        release.set()
        result = await asyncio.wait_for(first, 25)
        assert result["termination_cause"] == "NORMAL_CLEARING"
        assert result["bitrix24_status"] == "confirmed"
        assert result["turns"] >= 1
        await asyncio.wait_for(peer.peer_task, 5)
        await stand.close_session()
        assert peer.peer_task.done() and not peer.handlers and not peer.writers
        with store.transaction() as st:
            assert st.active is None
        assert stand.crm_calls.count("crm.timeline.comment.add") == 1

        # A fresh external switch connection, but the SAME persistent database
        # and recording directory. Do not initialize a new budget or slot.
        directory = tmp_path / "second-peer"
        directory.mkdir(mode=0o700)
        stand.peer = SwitchPeer(directory)
        stand.native = NativeModel()
        stand.provider_calls.clear()
        stand.comments.clear()
        stand._esl = await asyncio.start_server(stand.peer.handle, "127.0.0.1", 0)
        stand.args.esl_port = stand._esl.sockets[0].getsockname()[1]
        second = await asyncio.wait_for(staging_smoke.run(stand.args), 25)
        await asyncio.wait_for(stand.peer.peer_task, 5)
        uid2 = stand.peer.uuid
        assert uid2 != uid
        assert second["termination_cause"] == "NORMAL_CLEARING"
        assert second["bitrix24_status"] == "confirmed"
        assert second["turns"] >= 1
        assert sum(c.startswith("originate ") for c in peer.commands) == 1
        assert sum(c.startswith("originate ") for c in stand.peer.commands) == 1
        assert stand.crm_calls.count("crm.timeline.comment.add") == 2
        with store.transaction() as st:
            assert st.active is None
        with store._db() as db:
            assert set(db.execute("SELECT session_id FROM voice_budget_call")) == {(uid,), (uid2,)}
            assert set(db.execute("SELECT session_id FROM staging_budget_terminal")) == {(uid,), (uid2,)}
            assert set(db.execute("SELECT session_uuid,status FROM staging_smoke_outbox")) == {
                (uid, "confirmed"), (uid2, "confirmed")}
        with VoiceBudget(stand.args.state)._transaction() as db:
            assert all(voice_accounting.status(db, item)["terminal"] == 1 for item in (uid, uid2))
    finally:
        release.set()
        if first is not None and not first.done():
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
        await stand.close_session()
        await stand.stop()
    assert stand.peer.peer_task.done()
    assert not stand.peer.handlers and not stand.peer.writers
    assert stand._esl is None



def _recovery_metrics(name, record):
    """Emit measured timing only after the accepted scenario assertions pass."""
    root = os.getenv("D06_METRICS_DIR")
    if root:
        path = Path(root)
        path.mkdir(parents=True, exist_ok=True)
        target = path / (name + ".json")
        target.write_text(json.dumps(record, indent=2, allow_nan=False), encoding="utf-8")
    print("D06_RECOVERY " + json.dumps(record, allow_nan=False))


async def _wait_child_marker(process, marker, log):
    import asyncio
    deadline = asyncio.get_running_loop().time() + 20
    while not marker.exists() or marker.read_text(encoding="utf-8") != "ready":
        assert process.poll() is None, log.read_text(encoding="utf-8", errors="replace")
        assert asyncio.get_running_loop().time() < deadline, "child did not reach active call"
        await asyncio.sleep(.02)


async def _kill_child(process):
    import asyncio
    if process is not None:
        if process.poll() is None:
            process.kill()
        await asyncio.wait_for(asyncio.to_thread(process.wait, 5), 6)


@pytest.mark.asyncio
async def test_d06_a02_reconciliation_after_real_process_kill(
        tmp_path, monkeypatch, environment, isolated_repos, api_client):
    """Actual process death after ESL ACK; real A02 HTTP and TCP query boundary."""
    import asyncio
    import subprocess
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from uuid import uuid4
    from core import call_handler, esl_client, voice_accounting
    from core.voice_budget import VoiceBudget
    from middleware import auth, outbound_session
    from middleware.database import get_connection
    from tests.integration.test_d01_smoke import register_tariff

    monkeypatch.setattr(auth, "API_KEY", "offline-test-key")
    monkeypatch.setattr(call_handler, "_active_handler", None)
    monkeypatch.setenv("DIALER_REQUIRE_VERSIONED_TARIFF", "1")
    budget = VoiceBudget(isolated_repos.path)
    budget.initialize()
    budget.configure_period("test", 10000000)
    register_tariff(SimpleNamespace(state=isolated_repos.path))
    uid = str(uuid4())
    stand = D01Stand(tmp_path, monkeypatch)
    process = None
    marker = tmp_path / "middleware-child-ready"
    log = tmp_path / "middleware-child.log"
    child = """
import asyncio
import sys
from pathlib import Path
from middleware import database, outbound_session
from core.esl_client import ESLClient

async def main():
    database.DB_PATH = sys.argv[1]
    uid = sys.argv[2]
    esl = ESLClient()
    assert await esl.connect()
    outbound_session.claim(uid, phone="79000000001", scenario="cold_call",
                           budget_hold=("test", "test", 5000000))
    assert await esl.originate("79000000001", caller_id="79000000002",
                               session_uuid=uid) == uid
    assert outbound_session.transition(uid, "acknowledged")
    Path(sys.argv[3]).write_text("ready", encoding="utf-8")
    await asyncio.Event().wait()

asyncio.run(main())
"""
    try:
        await stand.begin()
        peer = stand.peer
        monkeypatch.setattr(esl_client, "ESL_HOST", "127.0.0.1")
        monkeypatch.setattr(esl_client, "ESL_PORT", stand.args.esl_port)
        monkeypatch.setattr(esl_client, "ESL_PASSWORD", "offline-secret")
        replies = iter(["true", None, "-ERR false", "false"])
        send = peer.send

        async def send_with_exists(writer, header, body=""):
            if (header == "Content-Type: api/response" and peer.commands
                    and peer.commands[-1].startswith("uuid_exists ")):
                reply = next(replies)
                if reply is None:
                    writer.close()
                    return
                body = reply
            await send(writer, header, body)

        monkeypatch.setattr(peer, "send", send_with_exists)
        env = dict(os.environ, ESL_HOST="127.0.0.1", ESL_PORT=str(stand.args.esl_port),
                   ESL_PASSWORD="offline-secret", SIP_PROFILE="test_gateway",
                   DIALER_REQUIRE_VERSIONED_TARIFF="1")
        with log.open("wb") as stream:
            process = subprocess.Popen(
                [sys.executable, "-c", child, isolated_repos.path, uid, str(marker)],
                cwd=Path(__file__).resolve().parents[2], env=env,
                stdout=stream, stderr=subprocess.STDOUT)
        await _wait_child_marker(process, marker, log)
        assert peer.uuid == uid
        assert sum(c.startswith("originate ") for c in peer.commands) == 1
        snapshot = outbound_session.current()
        assert snapshot["session_uuid"] == uid and snapshot["phase"] == "acknowledged"
        assert budget.summary("test")["reserved_micro"] == 5000000
        kill_at = time.perf_counter()
        await _kill_child(process)
        killed_at = time.perf_counter()
        assert process.returncode != 0

        # A new ESL client represents the restarted process. Its durable guard
        # prevents reconnect/originate even though it has no in-memory call.
        restarted = esl_client.ESLClient()
        restarted.set_reconciliation_guard(lambda: outbound_session.current() is not None)
        commands = list(peer.commands)
        assert not await restarted.reconnect_idle()
        assert peer.commands == commands
        await restarted.disconnect()
        headers = {"X-API-Key": "offline-test-key"}
        response = await api_client.get("/api/call/reconciliation", headers=headers)
        assert response.status_code == 200 and response.json()["session"] == snapshot
        decisions = [(409, "channel_exists"), (503, "unavailable"),
                     (503, "unavailable"), (200, "released")]
        timings = []
        for index, (status, decision) in enumerate(decisions, 1):
            request_at = time.perf_counter()
            response = await api_client.post("/api/call/reconcile/" + uid, headers=headers)
            assert response.status_code == status
            timings.append({"status": status, "decision": decision,
                            "latency_ms": round((time.perf_counter()-request_at)*1000, 3)})
            if decision == "released":
                released_at = time.perf_counter()
            result = response.json() if status == 200 else response.json()["detail"]
            assert result["decision"] == decision and result["session_uuid"] == uid
            assert peer.commands == commands + ["uuid_exists " + uid] * index
            if decision != "released":
                assert outbound_session.current() == snapshot
                with pytest.raises(RuntimeError, match="unresolved outbound session"):
                    outbound_session.claim(str(uuid4()))
                assert isolated_repos.calls.get_by_call_id(uid) is None
            else:
                assert outbound_session.current() is None
            assert budget.summary("test")["reserved_micro"] == 5000000
        record = isolated_repos.calls.get_by_call_id(uid)
        assert record.outcome == "technical_failure"
        assert record.hangup_cause == "confirmed_absent"
        assert record.phone == "79000000001"
        with get_connection() as db:
            audit = db.execute("SELECT decision FROM outbound_reconciliation_audit "
                               "WHERE session_uuid=? ORDER BY id", (uid,)).fetchall()
            assert [row[0] for row in audit] == [d for _, d in decisions]
            assert db.execute("SELECT count(*) FROM calls WHERE call_id=?", (uid,)).fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM crm_outbox").fetchone()[0] == 0
            assert voice_accounting.status(db, uid)["terminal"] == 1
        response = await api_client.post("/api/call/reconcile/" + uid, headers=headers)
        assert response.status_code == 409
        assert peer.commands == commands + ["uuid_exists " + uid] * 4
        uid2 = str(uuid4())
        outbound_session.claim(uid2, budget_hold=("test", "test", 5000000))
        assert outbound_session.current()["session_uuid"] == uid2
        # Explicit new admission is allowed; reconciliation itself never dials.
        assert sum(c.startswith("originate ") for c in peer.commands) == 1
        _recovery_metrics("a02-restart", {"ok": True, "scenario": "real_process_kill_a02",
            "kill_ms": round((killed_at-kill_at)*1000, 3),
            "kill_to_release_ms": round((released_at-kill_at)*1000, 3),
            "kill_to_new_admission_ms": round((time.perf_counter()-kill_at)*1000, 3),
            "decisions": timings, "original_originate": 1, "duplicate_originate": 0,
            "terminal_records": 1, "crm_writes": 0, "old_slot_released": True})
    finally:
        await _kill_child(process)
        await stand.close_session()
        await stand.stop()


@pytest.mark.asyncio
async def test_d06_d01_real_process_kill_keeps_reservation(tmp_path, monkeypatch, environment):
    """Kill a full D01 smoke process after audible greeting, then reopen its DB."""
    import asyncio
    import json
    import subprocess
    import sys
    from pathlib import Path
    import aiohttp
    from core import smoke_crm, voice_accounting
    from core.provider_state_store import ProviderStateStore
    from core.voice_budget import VoiceBudget
    from scripts import staging_smoke

    stand = D01Stand(tmp_path, monkeypatch)
    process = None
    active = asyncio.Event()
    log = tmp_path / "d01-child.log"
    child = """
import asyncio
import json
import sys
from types import SimpleNamespace
from pytest import MonkeyPatch
from scripts import staging_smoke
from tests.integration.d01_harness import D01Stand
from tests.integration.test_d01_smoke import NativeModel

async def main():
    with MonkeyPatch.context() as mp:
        stand = D01Stand(sys.argv[1], mp)
        stand.args = SimpleNamespace(**json.loads(sys.argv[2]))
        stand.native = NativeModel()
        await stand.start()
        try:
            await staging_smoke.run(stand.args)
        finally:
            await stand.stop()

asyncio.run(main())
"""
    try:
        # Apply the same offline-only host adapters in the parent and child.
        # Otherwise Windows rejects recording permissions before reaching
        # the durable reservation guard, which is the behavior under test.
        await stand.start()
        await stand.begin()
        peer = stand.peer

        async def media(url):
            async with aiohttp.ClientSession() as http, http.ws_connect(
                    url, headers={"Authorization": peer.token}) as ws:
                greeting = await ws.receive(timeout=5)
                assert greeting.type == aiohttp.WSMsgType.BINARY and greeting.data
                active.set()
                async for message in ws:
                    assert message.type == aiohttp.WSMsgType.BINARY

        monkeypatch.setattr(peer, "media", media)
        with log.open("wb") as stream:
            process = subprocess.Popen(
                [sys.executable, "-c", child, str(tmp_path), json.dumps(vars(stand.args), default=str)],
                cwd=Path(__file__).resolve().parents[2], env=dict(os.environ),
                stdout=stream, stderr=subprocess.STDOUT)
        try:
            await asyncio.wait_for(active.wait(), 20)
        except TimeoutError:
            raise AssertionError(log.read_text(encoding="utf-8", errors="replace"))
        uid = peer.uuid
        store = ProviderStateStore(stand.args.state)
        with store.transaction() as st:
            assert st.active is not None and st.active[0] == uid
        assert process.poll() is None
        kill_at = time.perf_counter()
        await _kill_child(process)
        killed_at = time.perf_counter()
        assert process.returncode != 0
        await asyncio.wait_for(peer.peer_task, 5)
        commands = list(peer.commands)
        assert sum(c.startswith("originate ") for c in commands) == 1
        assert not any(c.startswith("uuid_kill ") for c in commands)
        with pytest.raises(staging_smoke.SmokeFailure) as error:
            await asyncio.wait_for(staging_smoke.run(stand.args), 5)
        blocked_at = time.perf_counter()
        assert "unreconciled session" in str(error.value.__cause__)
        assert peer.commands == commands
        with store.transaction() as st:
            assert st.active is not None and st.active[0] == uid
        with store._db() as db:
            assert db.execute("SELECT session_id FROM voice_budget_call").fetchall() == [(uid,)]
            assert not db.execute("SELECT session_id FROM staging_budget_terminal").fetchall()
        with VoiceBudget(stand.args.state)._transaction() as db:
            assert voice_accounting.status(db, uid)["terminal"] == 0
        assert VoiceBudget(stand.args.state).summary("test")["reserved_micro"] == 5000000
        assert smoke_crm.state(store, uid) is None
        assert not stand.crm_calls
        _recovery_metrics("d01-restart", {"ok": True, "scenario": "real_process_kill_d01",
            "kill_ms": round((killed_at-kill_at)*1000, 3),
            "kill_to_retry_block_ms": round((blocked_at-kill_at)*1000, 3),
            "original_originate": 1, "duplicate_originate": 0, "crm_writes": 0,
            "old_slot_released": False, "recovery_ms": None,
            "outcome": "unresolved_slot_retained"})
    finally:
        await _kill_child(process)
        await stand.close_session()
        await stand.stop()
