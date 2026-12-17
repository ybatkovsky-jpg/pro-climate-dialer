"""Tests for the legacy v8 voice adapter and its channel surface."""
import asyncio
import json
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from plugin_runtime.client import ChannelClient
from plugin_runtime.protocol import ChannelConfig, ChannelError
from plugin_runtime.server import MethodRegistry, create_channel_router
from plugins.legacy_voice import (
    LegacyCallConfig,
    LegacyCallManager,
    legacy_channel_handlers,
)


PHONE = "+70000000000"
SECRET = "0123456789abcdef0123456789abcdef"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _fake_agent(tmp_path: Path) -> Path:
    path = tmp_path / "fake_agent.py"
    path.write_text(
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "marker = os.environ.get('FAKE_LEGACY_MARKER')\n"
        "if marker:\n"
        "    Path(marker).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n"
        "time.sleep(float(os.environ.get('FAKE_LEGACY_SLEEP', '0')))\n"
        "raise SystemExit(int(os.environ.get('FAKE_LEGACY_EXIT', '0')))\n",
        encoding="utf-8",
    )
    return path


def _manager(
    tmp_path: Path,
    *,
    enabled: bool = True,
    allowed_phones=frozenset({"70000000000"}),
    budget: tuple[str, str, str] | None = ("2026-12", "legacy-test", "1.00"),
) -> LegacyCallManager:
    return LegacyCallManager(LegacyCallConfig(
        enabled=enabled,
        agent_path=_fake_agent(tmp_path),
        python_executable=sys.executable,
        state_path=tmp_path / "state.sqlite",
        log_dir=tmp_path / "logs",
        scenario_dir=REPO_ROOT / "config" / "scenarios",
        allowed_phones=allowed_phones,
        budget=budget,
        timeout_s=10,
        initialize_state=False,
    ))


async def _wait_for_terminal(manager: LegacyCallManager, call_id: str):
    deadline = time.monotonic() + 5
    while True:
        status = manager.status(call_id)
        if status["state"] not in {"starting", "running"}:
            return status
        if time.monotonic() > deadline:
            pytest.fail(f"legacy call did not finish: {status}")
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_legacy_manager_starts_old_agent_with_scenario_and_budget(tmp_path, monkeypatch):
    marker = tmp_path / "agent-argv.json"
    monkeypatch.setenv("FAKE_LEGACY_MARKER", str(marker))
    manager = _manager(tmp_path)

    job = await manager.start(PHONE, "cold_call")
    status = await _wait_for_terminal(manager, job["call_id"])
    assert status["state"] == "completed"
    assert status["return_code"] == 0

    argv = json.loads(marker.read_text(encoding="utf-8"))
    assert argv[argv.index("--call") + 1] == PHONE
    assert argv[argv.index("--scenario") + 1] == "cold_call"
    assert argv[argv.index("--budget-period") + 1] == "2026-12"
    assert argv[argv.index("--tariff-revision") + 1] == "legacy-test"
    assert argv[argv.index("--reserve-rub") + 1] == "1.00"
    assert "--confirm-internal-test" in argv


@pytest.mark.asyncio
async def test_legacy_manager_reports_nonzero_exit(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_LEGACY_EXIT", "2")
    manager = _manager(tmp_path)
    job = await manager.start(PHONE, "cold_call")
    status = await _wait_for_terminal(manager, job["call_id"])
    assert status["state"] == "failed"
    assert status["return_code"] == 2


@pytest.mark.asyncio
async def test_legacy_manager_refuses_disabled_calls(tmp_path):
    manager = _manager(tmp_path, enabled=False)
    with pytest.raises(ChannelError) as caught:
        await manager.start(PHONE, "cold_call")
    assert caught.value.code == "legacy_calls_disabled"


@pytest.mark.asyncio
async def test_legacy_manager_phone_allowlist_and_budget_guard(tmp_path):
    not_allowed = _manager(tmp_path, allowed_phones=frozenset({"79000000000"}))
    with pytest.raises(ChannelError) as caught:
        await not_allowed.start(PHONE, "cold_call")
    assert caught.value.code == "phone_not_allowed"

    no_budget = _manager(tmp_path, budget=None)
    with pytest.raises(ChannelError) as caught:
        await no_budget.start(PHONE, "cold_call")
    assert caught.value.code == "legacy_budget_not_configured"


@pytest.mark.asyncio
async def test_legacy_manager_rejects_unknown_scenario(tmp_path):
    manager = _manager(tmp_path)
    with pytest.raises(ChannelError) as caught:
        await manager.start(PHONE, "not-a-real-scenario")
    assert caught.value.code == "unknown_scenario"


@pytest.mark.asyncio
async def test_legacy_channel_bridge_starts_and_reports_call(tmp_path, monkeypatch):
    marker = tmp_path / "agent-argv.json"
    monkeypatch.setenv("FAKE_LEGACY_MARKER", str(marker))
    manager = _manager(tmp_path)
    server_config = ChannelConfig(
        node_id="voice-test",
        secret=SECRET,
        plugin="voice",
        allowed_nodes=frozenset({"studio-test"}),
    )
    registry = MethodRegistry("voice")
    for name, handler in legacy_channel_handlers(manager).items():
        registry.register(name, handler)
    app = FastAPI()
    app.include_router(create_channel_router(server_config, registry))
    client = ChannelClient(
        ChannelConfig(node_id="studio-test", secret=SECRET, plugin="studio"),
        {"voice": "http://voice"},
        transport=httpx.ASGITransport(app=app),
    )

    scenarios = await client.rpc("voice", "voice.scenario.list")
    assert "cold_call" in scenarios["scenarios"]

    job = await client.rpc(
        "voice", "voice.call.start", {"phone": PHONE, "scenario": "cold_call"}
    )
    deadline = time.monotonic() + 5
    while True:
        status = await client.rpc(
            "voice", "voice.call.status", {"call_id": job["call_id"]}
        )
        if status["state"] not in {"starting", "running"}:
            break
        if time.monotonic() > deadline:
            pytest.fail(f"legacy channel call did not finish: {status}")
        await asyncio.sleep(0.05)
    assert status["state"] == "completed"
