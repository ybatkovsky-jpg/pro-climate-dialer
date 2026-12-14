"""Smoke uses the actual staging entry point once, with external call mocked."""
import wave
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from core.provider_state_store import ProviderStateStore
from core.voice_budget import VoiceBudget
from scripts import staging_smoke


def arguments(tmp_path):
    directory = tmp_path / "records"
    directory.mkdir(mode=0o700)
    state = tmp_path / "state.sqlite"
    ProviderStateStore(state).initialize()
    VoiceBudget(state).configure_period("test", 10000000)
    return staging_smoke.parser().parse_args([
        "--call", "79000000001", "--state", str(state), "--caller-id", "79000000002",
        "--gateway", "test_gateway", "--tone-dir", "/models/tone", "--llm-model", "llm",
        "--tts-model", "tts", "--record-dir", str(directory),
        "--confirm-internal-test", "--confirm-commercial-module", "--confirm-recording",
        "--budget-period", "test", "--tariff-revision", "test", "--reserve-rub", "5",
    ])


@pytest.fixture
def environment(monkeypatch):
    for name in ("SIP_GATEWAY", "CALLER_ID", "ESL_HOST", "ESL_PORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ESL_PASSWORD", "offline-secret")
    monkeypatch.setenv("STAGING_INTERNAL_PHONE", "+79000000001")


@pytest.mark.asyncio
async def test_smoke_one_call_exact_report(tmp_path, monkeypatch, environment):
    args = arguments(tmp_path)
    session = str(uuid4())
    async def external_call(parsed, *, observation):
        assert parsed.mode == "local" and parsed.scenario == "free"
        assert parsed.queue_job is None and not parsed.catalog
        path = parsed.record_dir / (session + ".wav")
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\x00\x00" * 8000 * 4)
        observation.update(ttfa_samples_ms=[120, 450, 300], turns=3, barge_in=1,
                           termination_cause="NORMAL_CLEARING", answered_monotonic=10,
                           ended_monotonic=14, recording_candidate=str(path))
        return session
    call = AsyncMock(side_effect=external_call)
    monkeypatch.setattr(staging_smoke, "run_duplex", call)
    result = await staging_smoke.run(args)
    call.assert_awaited_once()
    assert result == {
        "ttfa_p50_ms": 300, "ttfa_max_ms": 450, "turns": 3, "barge_in": 1,
        "termination_cause": "NORMAL_CLEARING", "duration_s": 4,
        "cost_per_minute_rub": None,
        "recording_path": str(args.record_dir / (session + ".wav")),
        "bitrix24_status": "not_sent",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["confirm_internal_test", "confirm_commercial_module", "confirm_recording", "allowlist"])
async def test_smoke_rejects_before_call(tmp_path, monkeypatch, environment, missing):
    args = arguments(tmp_path)
    if missing == "allowlist":
        monkeypatch.setenv("STAGING_INTERNAL_PHONE", "79000000099")
    else:
        setattr(args, missing, False)
    call = AsyncMock()
    monkeypatch.setattr(staging_smoke, "run_duplex", call)
    with pytest.raises(ValueError):
        await staging_smoke.run(args)
    call.assert_not_awaited()
