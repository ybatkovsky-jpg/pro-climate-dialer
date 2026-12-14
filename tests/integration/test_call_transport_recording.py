"""Real CallHandler lifecycle with mocked external transports only."""
import asyncio
import os
import time
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

import core.call_handler as call_module
import core.esl_client as esl_module
from core.call_handler import CallConfig, CallHandler, CallState
from core.recording_validation import wav_duration
from middleware.models import CallRecord


@pytest.fixture
def transports(monkeypatch):
    esl = SimpleNamespace(is_connected=True, hangup=AsyncMock(return_value=True),
                          start_record=AsyncMock(return_value=True),
                          stop_record=AsyncMock(return_value=True))
    rt = MagicMock()
    rt.is_connected = True
    rt.connect = AsyncMock(return_value=True)
    rt.disconnect = AsyncMock()
    monkeypatch.setattr(call_module, "esl_client", esl)
    monkeypatch.setattr(call_module, "create_realtime_client", lambda: rt)
    return esl, rt


async def wait_active(handler):
    async with asyncio.timeout(2):
        while handler.state is not CallState.ACTIVE:
            await asyncio.sleep(.001)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport,reason", [
    ("esl", "esl_disconnected"), ("ws", "websocket_disconnected"),
])
async def test_active_transport_loss_terminates_once(transports, transport, reason, isolated_repos):
    esl, rt = transports
    handler = CallHandler(CallConfig(phone="79000000001", record=False))
    async def save(metrics):
        isolated_repos.calls.create(CallRecord(
            call_id=metrics.call_id, phone=metrics.phone, status=metrics.state.value,
            outcome=metrics.outcome, duration_s=metrics.duration_s,
            hangup_cause=metrics.hangup_cause,
        ))
    callback = AsyncMock(side_effect=save)
    handler.on_complete(callback)
    uuid = str(uuid4())
    task = asyncio.create_task(handler.start(uuid))
    try:
        await wait_active(handler)
        if transport == "esl":
            esl.is_connected = False
        else:
            rt.is_connected = False
        await asyncio.wait_for(task, 2)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    # Technical failures deliberately terminate in FAILED, never COMPLETED.
    assert handler.state is CallState.FAILED
    assert not handler.is_active
    assert handler.metrics.outcome == "technical_failure"
    assert handler.metrics.hangup_cause == reason
    assert handler.metrics.duration_s > 0
    esl.hangup.assert_awaited_once_with(uuid)
    rt.disconnect.assert_awaited_once()
    callback.assert_awaited_once()
    await handler._cleanup()
    esl.hangup.assert_awaited_once()
    callback.assert_awaited_once()
    saved = isolated_repos.calls.get_by_call_id(handler.call_id)
    assert saved.status == "failed"
    assert saved.outcome == "technical_failure"
    assert saved.hangup_cause == reason
    assert saved.duration_s == handler.metrics.duration_s


@pytest.mark.asyncio
async def test_recording_lifecycle_valid_wav_persisted(transports, tmp_path, monkeypatch, isolated_repos):
    esl, rt = transports
    # The mock emulates FreeSWITCH writing to a reserved private POSIX file.
    monkeypatch.setattr(esl_module, "RECORD_DIR", str(tmp_path))
    if os.name == "posix":
        tmp_path.chmod(0o700)
    uuid = str(uuid4())
    handler = CallHandler(CallConfig(phone="79000000001", record=True))
    async def start_record(session, path):
        assert session == uuid
        if os.name == "posix":
            from core.recording_validation import prepare_recording
            assert str(prepare_recording(tmp_path, session)) == path
        with wave.open(path, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(8000)
            wav.writeframes(b"\x00\x00" * 8000)
        return True
    esl.start_record.side_effect = start_record
    async def save(metrics):
        isolated_repos.calls.create(CallRecord(
            call_id=metrics.call_id, phone=metrics.phone,
            status=metrics.state.value, outcome=metrics.outcome,
            duration_s=metrics.duration_s, recording_path=metrics.recording_path,
        ))
    handler.on_complete(save)
    if os.name != "posix":
        # Emulated transport only: the actual live recording validator refuses non-POSIX.
        monkeypatch.setattr("core.recording_validation.validate_private_recording", wav_duration)
    task = asyncio.create_task(handler.start(uuid))
    try:
        await wait_active(handler)
        await asyncio.sleep(1)
        await handler.handle_hangup_event("NORMAL_CLEARING")
        await asyncio.wait_for(task, 2)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert handler.state is CallState.COMPLETED
    esl.start_record.assert_awaited_once_with(uuid, str(tmp_path / f"{uuid}.wav"))
    esl.stop_record.assert_awaited_once_with(uuid)
    saved = isolated_repos.calls.get_by_call_id(handler.call_id)
    assert saved.recording_path == str(tmp_path / f"{uuid}.wav")
    assert wav_duration(saved.recording_path) == 1.0
    assert handler.metrics.diagnostics["recording_duration_s"] == 1.0
    assert abs(saved.duration_s - wav_duration(saved.recording_path)) < .35


@pytest.mark.asyncio
async def test_transport_disconnect_while_recording_does_not_repeat_stop(transports, isolated_repos):
    esl, _ = transports
    handler = CallHandler(CallConfig(phone="79000000001", record=True))
    uid = str(uuid4())
    esl.stop_record.side_effect = ConnectionError("lost transport")
    async def save(metrics):
        isolated_repos.calls.create(CallRecord(call_id=metrics.call_id, phone=metrics.phone,
            outcome=metrics.outcome, recording_path=metrics.recording_path,
            recording_error=metrics.recording_error, status=metrics.state.value))
    callback = AsyncMock(side_effect=save)
    handler.on_complete(callback)
    task = asyncio.create_task(handler.start(uid))
    try:
        async with asyncio.timeout(2):
            while not handler._recording_started:
                await asyncio.sleep(.001)
        esl.is_connected = False
        await asyncio.wait_for(task, 2)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert handler.metrics.outcome == "technical_failure"
    assert handler.metrics.hangup_cause == "esl_disconnected"
    assert handler.metrics.recording_error == "stop:ConnectionError"
    assert handler.metrics.recording_path == ""
    esl.stop_record.assert_awaited_once_with(uid)
    callback.assert_awaited_once()
    saved = isolated_repos.calls.get_by_call_id(handler.call_id)
    await handler._cleanup()
    esl.stop_record.assert_awaited_once_with(uid)
    callback.assert_awaited_once()
    assert isolated_repos.calls.get_by_call_id(handler.call_id) == saved
