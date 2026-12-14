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
