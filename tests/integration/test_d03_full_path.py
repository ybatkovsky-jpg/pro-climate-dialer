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
