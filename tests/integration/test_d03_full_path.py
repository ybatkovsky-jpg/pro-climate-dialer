"""D06/D03: full production-path sessions (D01 stand: staging_smoke.run, real
SwitchPeer ESL/PCM and real local HTTP boundary), sequential by design.

D06_SESSIONS=1 (default smoke), 10, 104 for the extended series.
"""
import os
import time

import pytest

from tests.integration.d01_harness import D01Stand
from tests.integration.test_staging_smoke import environment  # noqa: F401 (fixture)

SESSIONS = int(os.environ.get("D06_SESSIONS", "1"))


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
