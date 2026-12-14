"""Smoke uses the actual staging entry point once, with external call mocked."""
import wave
import os
import json
import sqlite3
import sys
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
        observation["on_session"](session)
        assert parsed.mode == "local" and parsed.scenario == "free"
        assert parsed.queue_job is None and not parsed.catalog
        path = parsed.record_dir / (session + ".wav")
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\x00\x00" * 8000 * 4)
        if os.name == "posix":
            path.chmod(0o600)
        observation.update(ttfa_samples_ms=[120, 450, 300], turns=3, barge_in=1,
                           termination_cause="NORMAL_CLEARING", answered_monotonic=10,
                           ended_monotonic=14, recording_candidate=str(path))
        return session
    call = AsyncMock(side_effect=external_call)
    monkeypatch.setattr(staging_smoke, "run_duplex", call)
    result = await staging_smoke.run(args)
    call.assert_awaited_once()
    artifact = tmp_path / ("smoke-" + session + ".json")
    assert json.loads(artifact.read_text(encoding="utf-8")) == {"session_uuid": session}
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


@pytest.mark.asyncio
async def test_failure_after_session_keeps_partial_report_and_uuid(tmp_path, monkeypatch, environment):
    args = arguments(tmp_path)
    session = str(uuid4())
    args.session_artifact = str(tmp_path / "correlation.json")
    async def external_call(parsed, *, observation):
        observation["on_session"](session)
        observation.update(turns=2, barge_in=1, ttfa_samples_ms=[100, 300])
        raise ConnectionError("simulated loss")
    call = AsyncMock(side_effect=external_call)
    monkeypatch.setattr(staging_smoke, "run_duplex", call)
    with pytest.raises(staging_smoke.SmokeFailure) as error:
        await staging_smoke.run(args)
    call.assert_awaited_once()
    assert json.loads((tmp_path / "correlation.json").read_text(encoding="utf-8")) == {"session_uuid": session}
    assert error.value.result == {
        "ttfa_p50_ms": 100, "ttfa_max_ms": 300, "turns": 2, "barge_in": 1,
        "termination_cause": "unconfirmed", "duration_s": None,
        "cost_per_minute_rub": None, "recording_path": None, "bitrix24_status": "not_sent",
    }


@pytest.mark.parametrize("settled,expected", [(None, None), (0, None), (2000000, None)])
def test_legacy_settlement_without_cdr_never_reports_cost(tmp_path, settled, expected):
    args = arguments(tmp_path)
    session = str(uuid4())
    VoiceBudget(args.state).reserve(session, "test", "test", 5000000)
    if settled is not None:
        VoiceBudget(args.state).settle(session, "test", settled)
    result = staging_smoke.report(args.state, session, {"answered_monotonic": 10, "ended_monotonic": 14})
    assert result["cost_per_minute_rub"] == expected


def test_cli_error_emits_json_and_nonzero_exit(tmp_path, monkeypatch, capsys):
    args = arguments(tmp_path)
    monkeypatch.setattr(staging_smoke, "parser", lambda: type("Parser", (), {"parse_args": lambda self: args})())
    monkeypatch.setattr(staging_smoke, "require_supported_live_host", lambda: None)
    monkeypatch.setattr(staging_smoke, "run", AsyncMock(side_effect=ConnectionError("test")))
    with pytest.raises(SystemExit) as exc:
        staging_smoke.main()
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert json.loads(output.out) == {
        "ttfa_p50_ms": None, "ttfa_max_ms": None, "turns": None, "barge_in": None,
        "termination_cause": "unconfirmed", "duration_s": None,
        "cost_per_minute_rub": None, "recording_path": None, "bitrix24_status": "unconfirmed",
    }
    assert "ConnectionError" in output.err


def test_session_artifact_never_overwrites(tmp_path):
    path = tmp_path / "session.json"
    first = str(uuid4())
    staging_smoke.persist_session(path, first)
    with pytest.raises(FileExistsError):
        staging_smoke.persist_session(path, str(uuid4()))
    assert json.loads(path.read_text(encoding="utf-8")) == {"session_uuid": first}
