"""A05: recording privacy, durable counters, and fault containment."""
import asyncio
import errno
import os
import sqlite3
import stat
import wave
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from core import recording_validation as recording
from core import esl_client as esl_module
from middleware.circuit_store import CircuitStore
from middleware.models import CallRecord, init_db
from middleware.queue import CallQueue


def test_private_directory_and_exclusive_file(tmp_path):
    directory = tmp_path / "records"
    uid = str(uuid4())
    if os.name != "posix":
        with pytest.raises(RuntimeError, match="not applicable.*unsupported"):
            recording.prepare_recording(directory, uid)
        assert not directory.exists()
        return
    path = recording.prepare_recording(directory, uid)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        recording.prepare_recording(directory, uid)
    path.chmod(0o644)
    with pytest.raises(PermissionError, match="0600"):
        recording.validate_private_recording(path)
    directory.chmod(0o755)
    with pytest.raises(PermissionError, match="0700"):
        recording.prepare_recording(directory, str(uuid4()))
    assert len(list(directory.iterdir())) == 1


@pytest.mark.asyncio
async def test_public_recording_directory_refuses_startup(tmp_path, monkeypatch):
    from middleware.app import create_app
    from core.esl_client import esl_client
    for name in ("ESL_PASSWORD", "API_KEY", "YANDEX_API_KEY"):
        monkeypatch.setenv(name, "offline-test-secret")
    directory = tmp_path / "public"
    directory.mkdir()
    if os.name == "posix":
        directory.chmod(0o755)
    monkeypatch.setattr(esl_module, "RECORD_DIR", str(directory))
    reconnect = AsyncMock()
    monkeypatch.setattr(esl_client, "reconnect_idle", reconnect)
    app = create_app()
    error, match = (PermissionError, "0700") if os.name == "posix" else (RuntimeError, "Live middleware requires verified POSIX permissions")
    with pytest.raises(error, match=match):
        await app.router.on_startup[0]()
    reconnect.assert_not_awaited()


@pytest.mark.asyncio
async def test_esl_reserves_private_file_before_record_command(tmp_path, monkeypatch):
    from core.esl_client import ESLClient, ESLMessage
    client = ESLClient()
    directory = tmp_path / "recordings"
    monkeypatch.setattr(esl_module, "RECORD_DIR", str(directory))
    uid = str(uuid4())
    path = directory / (uid + ".wav")
    async def ack(command):
        assert command == f"uuid_record {uid} start {path}"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        msg = ESLMessage()
        msg.body = "+OK"
        return msg
    send = AsyncMock(side_effect=ack)
    monkeypatch.setattr(client, "_send_api", send)
    if os.name != "posix":
        with pytest.raises(RuntimeError, match="not applicable"):
            await client.start_record(uid, str(path))
        send.assert_not_awaited()
        return
    assert await client.start_record(uid, str(path))
    send.assert_awaited_once()
    with pytest.raises(FileExistsError):
        await client.start_record(uid, str(path))
    send.assert_awaited_once()


@pytest.mark.asyncio
async def test_esl_enospc_never_sends_start(tmp_path, monkeypatch):
    from core.esl_client import ESLClient
    client = ESLClient()
    monkeypatch.setattr(esl_module, "RECORD_DIR", str(tmp_path))
    def no_space(*args, **kwargs):
        raise OSError(errno.ENOSPC, "disk full")
    monkeypatch.setattr(recording, "prepare_recording", no_space)
    send = AsyncMock()
    monkeypatch.setattr(client, "_send_api", send)
    with pytest.raises(OSError) as exc:
        await client.start_record(str(uuid4()))
    assert exc.value.errno == errno.ENOSPC
    send.assert_not_awaited()


@pytest.mark.parametrize("kind", ["zero_bytes", "truncated", "not_pcm16"])
def test_wav_validation_rejects_bad_recording(tmp_path, kind):
    path = tmp_path / "recording.wav"
    if kind == "zero_bytes":
        path.write_bytes(b"")
    else:
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(1 if kind == "not_pcm16" else 2)
            wav.setframerate(8000)
            wav.writeframes(b"\x00" * 1600)
        if kind == "truncated":
            path.write_bytes(path.read_bytes()[:-10])
    with pytest.raises((EOFError, wave.Error, ValueError)):
        recording.wav_duration(path)


def test_persistent_recording_alert_and_circuit_are_independent(tmp_path, caplog):
    path = str(tmp_path / "counters.sqlite")
    q = CallQueue(CircuitStore(path))
    q.restore_circuit()
    q.record_recording_failure()
    q.record_recording_failure()
    restarted = CallQueue(CircuitStore(path))
    restarted.restore_circuit()
    assert restarted.stats["recording_failures"] == 2
    assert restarted.stats["consecutive_recording_failures"] == 2
    restarted.record_recording_failure()
    restarted.record_recording_failure()
    assert caplog.text.count("recording_failure_threshold_reached") == 1
    assert restarted.stats["recording_alert"] is True
    assert not restarted.paused
    assert restarted.stats["paused_reason"] is None
    assert restarted.stats["consecutive_technical_failures"] == 0
    restored = CallQueue(CircuitStore(path))
    restored.restore_circuit()
    assert restored.stats["recording_failures"] == 4
    assert restored.stats["consecutive_recording_failures"] == 4
    assert restored.stats["recording_alert"] is True
    restored.record_healthy_recording()
    for _ in range(3):
        restored.record_technical_failure()
    reason = restored.stats["paused_reason"]
    restored.record_recording_failure()
    final = CallQueue(CircuitStore(path))
    final.restore_circuit()
    assert final.stats["recording_failures"] == 5
    assert final.stats["consecutive_recording_failures"] == 1
    assert final.stats["paused_reason"] == reason
    assert final.paused


def test_call_insert_persists_counters_once_even_before_callback(isolated_repos):
    queue = CallQueue(CircuitStore(isolated_repos.path))
    queue.restore_circuit()
    row = CallRecord(call_id=str(uuid4()), outcome="appointment", recording_error="OSError")
    assert isolated_repos.calls.create(row, once=True)
    assert not isolated_repos.calls.create(row, once=True)
    # Restart directly after database commit; no completion callback executed.
    restarted = CallQueue(CircuitStore(isolated_repos.path))
    restarted.restore_circuit()
    assert restarted.stats["recording_failures"] == 1
    assert restarted.stats["consecutive_recording_failures"] == 1
    restarted.record_recording_failure(persisted=True)
    assert restarted.stats["recording_failures"] == 1
    isolated_repos.calls.create(CallRecord(call_id=str(uuid4()), recording_path="/private/ok.wav"))
    restarted.record_healthy_recording(persisted=True)
    assert restarted.stats["recording_failures"] == 1
    assert restarted.stats["consecutive_recording_failures"] == 0
    assert isolated_repos.calls.get_by_call_id(row.call_id).outcome == "appointment"
    assert not restarted.paused


def test_migration_backfills_recording_health_without_changing_history(isolated_repos):
    from middleware.database import get_connection
    with get_connection() as db, db:
        db.execute("DROP TRIGGER recording_health_after_call")
        db.execute("DROP TABLE recording_health")
    for uid, error, path in (("bad1", "OSError", ""), ("good", "", "/private/ok.wav"), ("bad2", "EOFError", "")):
        isolated_repos.calls.create(CallRecord(call_id=uid, recording_error=error, recording_path=path))
    init_db(isolated_repos.path)
    q = CallQueue(CircuitStore(isolated_repos.path))
    q.restore_circuit()
    assert q.stats["recording_failures"] == 2
    assert q.stats["consecutive_recording_failures"] == 1
    init_db(isolated_repos.path)
    q.restore_circuit()
    assert q.stats["recording_failures"] == 2
    assert isolated_repos.calls.get_by_call_id("bad1").recording_error == "OSError"
