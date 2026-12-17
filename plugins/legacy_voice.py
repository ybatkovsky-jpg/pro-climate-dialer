"""Adapter to the pre-Studio v8 dialer.

The voice plugin keeps the legacy call engine as its call path: one explicit
legacy YAML scenario at a time, ESL/FreeSWITCH and Yandex Realtime. The
existing v8 script already owns the media and provider state; this module
supervises it as a subprocess and exposes a small signed-channel surface.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from plugin_runtime.protocol import ChannelError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LEGACY_AGENT_PATH = PROJECT_ROOT / "fs_ai_agent_v8.py"
LEGACY_STATE_PATH = PROJECT_ROOT / "private" / "legacy-voice-state.sqlite"
LEGACY_SCENARIO_DIR = PROJECT_ROOT / "config" / "scenarios"

PHONE_RE = re.compile(r"^\+?[0-9]{10,15}$")
SCENARIO_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _truthy_env(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _positive_timeout() -> float:
    raw = os.getenv("PCL_VOICE_LEGACY_TIMEOUT_S", "240")
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("PCL_VOICE_LEGACY_TIMEOUT_S must be a number") from exc
    if value <= 0:
        raise ValueError("PCL_VOICE_LEGACY_TIMEOUT_S must be positive")
    return value


def _normalise_phone(value: str) -> str:
    return re.sub(r"\D", "", value)


def _allowed_phones() -> frozenset[str]:
    raw = os.getenv("PCL_VOICE_ALLOWED_PHONES", "")
    return frozenset(
        _normalise_phone(item)
        for item in raw.split(",")
        if item.strip() and _normalise_phone(item)
    )


def _budget_from_env() -> tuple[str, str, str] | None:
    period = os.getenv("DIALER_BUDGET_PERIOD", "").strip()
    revision = os.getenv("DIALER_TARIFF_REVISION", "").strip()
    reserve = os.getenv("DIALER_RESERVE_RUB", "").strip()
    return (period, revision, reserve) if period and revision and reserve else None


@dataclass(frozen=True)
class LegacyCallConfig:
    enabled: bool
    agent_path: Path
    python_executable: str
    state_path: Path
    log_dir: Path
    scenario_dir: Path
    allowed_phones: frozenset[str]
    budget: tuple[str, str, str] | None
    timeout_s: float = 240.0
    initialize_state: bool = True


@dataclass
class LegacyCallJob:
    call_id: str
    phone: str
    scenario: str
    state: str = "starting"
    pid: int | None = None
    return_code: int | None = None
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    error: str | None = None
    log_path: Path | None = None
    task: asyncio.Task[Any] | None = field(default=None, repr=False)

    def snapshot(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "phone": self.phone,
            "scenario": self.scenario,
            "state": self.state,
            "pid": self.pid,
            "return_code": self.return_code,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
        }


class LegacyCallManager:
    """Owns at most one legacy call at a time on this voice node."""

    def __init__(self, config: LegacyCallConfig):
        self.config = config
        self._jobs: dict[str, LegacyCallJob] = {}
        self._active: str | None = None
        self._scenario_cache: tuple[str, ...] | None = None

    @classmethod
    def from_env(cls) -> "LegacyCallManager":
        state_path = Path(
            os.getenv("PCL_VOICE_LEGACY_STATE", str(LEGACY_STATE_PATH))
        ).expanduser()
        log_dir = Path(
            os.getenv("PCL_VOICE_LEGACY_LOG_DIR", str(state_path.parent / "legacy-call-logs"))
        ).expanduser()
        return cls(LegacyCallConfig(
            enabled=_truthy_env("PCL_VOICE_ALLOW_LEGACY_CALLS"),
            agent_path=Path(
                os.getenv("PCL_VOICE_LEGACY_AGENT", str(LEGACY_AGENT_PATH))
            ).expanduser(),
            python_executable=os.getenv("PCL_VOICE_LEGACY_PYTHON", sys.executable),
            state_path=state_path,
            log_dir=log_dir,
            scenario_dir=Path(
                os.getenv("SCENARIOS_DIR", str(LEGACY_SCENARIO_DIR))
            ).expanduser(),
            allowed_phones=_allowed_phones(),
            budget=_budget_from_env(),
            timeout_s=_positive_timeout(),
        ))

    def scenarios(self) -> list[str]:
        if self._scenario_cache is None:
            names: set[str] = set()
            try:
                files = sorted(self.config.scenario_dir.glob("*.yaml")) + sorted(
                    self.config.scenario_dir.glob("*.yml")
                )
            except OSError:
                files = []
            for path in files:
                try:
                    data = yaml.safe_load(path.read_text(encoding="utf-8"))
                except (OSError, yaml.YAMLError):
                    continue
                name = data.get("name") if isinstance(data, dict) else None
                if isinstance(name, str) and SCENARIO_RE.fullmatch(name):
                    names.add(name)
            self._scenario_cache = tuple(sorted(names))
        return list(self._scenario_cache)

    def _prepare_sync(self) -> None:
        if not self.config.agent_path.is_file():
            raise FileNotFoundError("legacy v8 agent is not present")
        if self.config.initialize_state:
            from core.provider_state_store import ProviderStateStore
            ProviderStateStore(str(self.config.state_path)).initialize()
        self.config.log_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                self.config.log_dir.chmod(0o700)
            except OSError:
                pass

    def _prune_finished_jobs(self) -> None:
        if len(self._jobs) < 200:
            return
        finished = [
            call_id for call_id, job in self._jobs.items()
            if job.state not in {"starting", "running"}
        ]
        for call_id in finished[:len(self._jobs) - 199]:
            self._jobs.pop(call_id, None)

    async def start(self, phone: Any, scenario: Any = "cold_call") -> dict[str, Any]:
        if not self.config.enabled:
            raise ChannelError(
                "legacy_calls_disabled",
                "legacy calls are disabled on this node",
                403,
            )
        if not isinstance(phone, str) or not PHONE_RE.fullmatch(phone):
            raise ChannelError("invalid_phone", "phone must match ^\\+?[0-9]{10,15}$", 422)
        if not isinstance(scenario, str) or not SCENARIO_RE.fullmatch(scenario):
            raise ChannelError("invalid_scenario", "invalid legacy scenario name", 422)
        if self.config.allowed_phones:
            if _normalise_phone(phone) not in self.config.allowed_phones:
                raise ChannelError("phone_not_allowed", "phone is not in the legacy call allowlist", 403)
        available = self.scenarios()
        if available and scenario not in available:
            raise ChannelError("unknown_scenario", "legacy scenario is not available", 404)
        if self.config.budget is None:
            raise ChannelError(
                "legacy_budget_not_configured",
                "DIALER_BUDGET_PERIOD, DIALER_TARIFF_REVISION and DIALER_RESERVE_RUB are required",
                503,
            )
        current = self._jobs.get(self._active) if self._active else None
        if current is not None and current.state in {"starting", "running"}:
            raise ChannelError("call_in_progress", "a legacy call is already in progress", 409)
        self._active = None
        self._prune_finished_jobs()

        job = LegacyCallJob(call_id=uuid.uuid4().hex, phone=phone, scenario=scenario)
        self._jobs[job.call_id] = job
        self._active = job.call_id
        try:
            await asyncio.to_thread(self._prepare_sync)
        except Exception as exc:
            self._jobs.pop(job.call_id, None)
            self._active = None
            raise ChannelError(
                "legacy_call_unavailable",
                f"legacy call preparation failed: {type(exc).__name__}",
                503,
            ) from None
        job.task = asyncio.create_task(self._run(job))
        return job.snapshot()

    def status(self, call_id: Any) -> dict[str, Any]:
        if not isinstance(call_id, str) or not call_id:
            raise ChannelError("invalid_request", "call_id is required", 400)
        job = self._jobs.get(call_id)
        if job is None:
            raise ChannelError("call_not_found", "legacy call was not found", 404)
        return job.snapshot()

    @staticmethod
    async def _terminate(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=10)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()

    async def _run(self, job: LegacyCallJob) -> None:
        assert self.config.budget is not None
        period, revision, reserve = self.config.budget
        command = [
            self.config.python_executable,
            "-u",
            str(self.config.agent_path),
            "--call", job.phone,
            "--scenario", job.scenario,
            "--state", str(self.config.state_path),
            "--confirm-internal-test",
            "--budget-period", period,
            "--tariff-revision", revision,
            "--reserve-rub", reserve,
        ]
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        log_path = self.config.log_dir / f"{job.call_id}.log"
        job.log_path = log_path
        process: asyncio.subprocess.Process | None = None
        try:
            with open(log_path, "ab") as log_file:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdout=log_file,
                    stderr=asyncio.subprocess.STDOUT,
                    env=env,
                )
            job.pid = process.pid
            job.state = "running"
            try:
                return_code = await asyncio.wait_for(
                    process.wait(), timeout=self.config.timeout_s
                )
            except asyncio.TimeoutError:
                await self._terminate(process)
                job.state = "timed_out"
                job.return_code = process.returncode
            else:
                job.return_code = return_code
                job.state = "completed" if return_code == 0 else "failed"
        except asyncio.CancelledError:
            if process is not None:
                await self._terminate(process)
            job.state = "cancelled"
            raise
        except Exception as exc:
            job.state = "failed"
            job.error = type(exc).__name__
        finally:
            job.finished_at = time.time()
            if self._active == job.call_id:
                self._active = None


def legacy_channel_handlers(manager: LegacyCallManager) -> dict[str, Any]:
    async def call_start(params: dict[str, Any], context: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            raise ChannelError("invalid_request", "params must be an object", 400)
        return await manager.start(params.get("phone"), params.get("scenario", "cold_call"))

    def call_status(params: dict[str, Any], context: Any) -> dict[str, Any]:
        return manager.status(params.get("call_id"))

    def list_scenarios(params: dict[str, Any], context: Any) -> dict[str, Any]:
        return {"scenarios": manager.scenarios()}

    return {
        "voice.call.start": call_start,
        "voice.call.status": call_status,
        "voice.scenario.list": list_scenarios,
    }
