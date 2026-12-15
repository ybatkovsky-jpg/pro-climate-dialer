"""D03: measured offline load gate over the real staged pipeline.

Runs the actual staged duplex pipeline over the loopback media WebSocket and
the real local HTTP provider boundary. Only FreeSWITCH, native inference and
POSIX permissions are emulated. No real call, vendor API, model or account is
used.

Knobs (also set by the CI workflow):
  D03_SESSIONS      sequential full sessions (CI: 8; full run: 104)
  D03_FAULT_ROUNDS  teardown/recovery fault rounds (CI: 2; full run: 24)

Measured: input/output PCM frames, text-queue backpressure, STT/media
overflows, task count before/after, tracemalloc peak and process RSS delta.
Concurrency stays at MAX_CONCURRENT_CALLS = 1.
"""
import asyncio
import gc
from functools import lru_cache
import os
import statistics
import time
import tracemalloc
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest

from core.duplex_conversation import duplex_conversation
from core.freeswitch_media import MediaTransportError
from tests.integration.test_b06_pipeline import (
    OLD_NATIVE,
    SILENCE,
    VOICE,
    boundary,
    expected_audio,
    freeswitch,
    no_task_leaks,
    pipeline_tasks,
    until,
)


def _env_int(name, default, low=1, high=1000):
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError:
        pytest.fail(f"{name} must be an integer, got {raw!r}")
    if not low <= value <= high:
        pytest.fail(f"{name} must be in {low}..{high}, got {value}")
    return value


D03_SESSIONS = _env_int("D03_SESSIONS", 8, low=8)
D03_FAULT_ROUNDS = _env_int("D03_FAULT_ROUNDS", 2, low=2)


@lru_cache(maxsize=1)
def _windows_memory_api():
    """Initialize ctypes types/functions once, not for each 100ms sample."""
    import ctypes
    from ctypes import wintypes

    class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    function = psapi.GetProcessMemoryInfo
    function.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX), wintypes.DWORD]
    function.restype = wintypes.BOOL
    return PROCESS_MEMORY_COUNTERS_EX, function, kernel32.GetCurrentProcess()


def process_memory():
    """Measured working set and (Windows only) private committed bytes."""
    if os.name == "nt":
        try:
            import ctypes
            cls, function, handle = _windows_memory_api()
            counters = cls()
            counters.cb = ctypes.sizeof(counters)
            if function(handle, ctypes.byref(counters), counters.cb):
                return {"rss_bytes": int(counters.WorkingSetSize),
                        "private_bytes": int(counters.PrivateUsage)}
        except (OSError, AttributeError, ValueError):
            pass
    else:
        try:
            with open("/proc/self/statm", "rb") as handle:
                pages = int(handle.read().split()[1])
            return {"rss_bytes": pages * os.sysconf("SC_PAGE_SIZE"), "private_bytes": None}
        except (OSError, ValueError, AttributeError):
            pass
    return {"rss_bytes": None, "private_bytes": None}


def rss_bytes():
    return process_memory()["rss_bytes"]


@pytest.mark.asyncio
async def test_d03_sequential_sessions_load(tmp_path, boundary):
    """D03_SESSIONS sequential full sessions; bounded memory and no task leaks."""
    sessions = D03_SESSIONS
    baseline = pipeline_tasks()
    gc.collect()
    rss_before = rss_bytes()
    tracemalloc.start()
    heap_before, _ = tracemalloc.get_traced_memory()
    frames_in = frames_out = 0
    peak_heap = 0
    heap_samples = []
    started = time.monotonic()
    for _ in range(sessions):
        observation = {}
        llm_before, tts_before = len(boundary.llm_requests), len(boundary.tts_requests)
        async with freeswitch(tmp_path, boundary, capacity=50) as peer:
            task = asyncio.create_task(duplex_conversation(
                peer.bridge, *boundary.providers(), max_turns=1, pause_frames=5,
                observation=observation, input_timeout_s=5))
            try:
                await until(lambda: observation.get("phase") == "idle")
                await peer.send(VOICE, VOICE, VOICE, *([SILENCE] * 5))
                result = await asyncio.wait_for(task, 5)
                raw = await peer.read_ws_into_fifo(peer.bridge.frames_out)
                assert peer.drain_fifo() == raw
                assert result["turns"] == 1 and result["termination_reason"] == "max_turns"
                assert observation["stt_queue_overflows"] == 0
                assert peer.bridge.input_overflows == 0
                assert len(boundary.llm_requests) - llm_before == 1
                assert len(boundary.tts_requests) - tts_before >= 2
                peak = int(np.max(np.abs(np.frombuffer(raw, dtype="<i2").astype(np.int32))))
                assert 0 < peak < 32767
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            frames_in += peer.bridge.frames_in
            frames_out += peer.bridge.frames_out
        await no_task_leaks(baseline)
        gc.collect()
        current, peak = tracemalloc.get_traced_memory()
        heap_samples.append(current)
        peak_heap = max(peak_heap, peak)
    elapsed = time.monotonic() - started
    gc.collect()
    heap_after, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rss_after = rss_bytes()
    assert frames_in == sessions * 8
    assert frames_out > 0
    assert peak_heap < 64 * 1024 * 1024
    assert heap_after - heap_before < 2 * 1024 * 1024
    # Batch trend after warmup: a per-session leak of ~10 KiB would show up here.
    half = sessions // 2
    first_half = statistics.median(heap_samples[:half])
    second_half = statistics.median(heap_samples[half:])
    assert second_half - first_half < 512 * 1024, (
        f"python heap grows between halves: {first_half} -> {second_half}")
    if rss_before is not None and rss_after is not None:
        assert rss_after - rss_before < 64 * 1024 * 1024
    else:
        print("\nD03 note: RSS unavailable on this platform; only Python heap is asserted")
    from core import esl_client
    assert esl_client.MAX_CONCURRENT_CALLS == 1
    print(f"\nD03 load: sessions={sessions} frames_in={frames_in} frames_out={frames_out} "
          f"elapsed_s={elapsed:.2f} peak_python_heap_bytes={peak_heap} "
          f"heap_half_medians={first_half}->{second_half} "
          f"rss_before={rss_before} rss_after={rss_after}")


@pytest.mark.asyncio
async def test_d03_pcm_burst_overflow_fails_closed(tmp_path, boundary):
    """A PCM burst larger than the bounded media queue overflows and stops the
    session; the input is never silently dropped."""
    observation = {}
    async with freeswitch(tmp_path, boundary, capacity=4) as peer:
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, *boundary.providers(), max_turns=1, pause_frames=5,
            observation=observation, input_timeout_s=5))
        try:
            await until(lambda: observation.get("phase") == "idle")
            # A burst far beyond the bounded queue: the media bridge must fail
            # closed, count the overflow and stop this session only.
            await peer.send(*([VOICE] * 16))
            with pytest.raises(MediaTransportError) as error:
                await asyncio.wait_for(task, 10)
            assert error.value.media_reason == "media_input_overflow"
            assert peer.bridge.input_overflows >= 1
            assert observation["termination_reason"] == "media_input_overflow"
            assert peer.bridge.frames_in <= 4
            print(f"\nD03 pcm: input_overflows={peer.bridge.input_overflows} "
                  f"frames_in={peer.bridge.frames_in}")
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_d03_text_queue_backpressure(tmp_path, boundary):
    """A long reply fills the bounded text queue and measurably backpressures
    the LLM stream instead of growing memory without limit."""
    boundary.long_reply = True
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, *boundary.providers(), max_turns=1, pause_frames=5,
            observation=observation, input_timeout_s=5))
        try:
            await until(lambda: observation.get("phase") == "idle")
            await peer.send(VOICE, VOICE, VOICE, *([SILENCE] * 5))
            result = await asyncio.wait_for(task, 30)
            raw = await peer.read_ws_into_fifo(peer.bridge.frames_out)
            assert peer.drain_fifo() == raw
            metrics = result["pipeline_metrics"]
            assert metrics["text_queue_peak"] == 32
            assert metrics["text_backpressure_waits"] > 0
            assert observation["text_backpressure_waits"] == metrics["text_backpressure_waits"]
            print(f"\nD03 text queue: peak={metrics['text_queue_peak']} "
                  f"backpressure_waits={metrics['text_backpressure_waits']}")
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            boundary.long_reply = False


@pytest.mark.asyncio
async def test_d03_teardown_retries_without_leaks(tmp_path, boundary):
    """D03_FAULT_ROUNDS cancelled greeter turns: flush is confirmed, the
    provider stream closes and the next session starts on a clean pipeline."""
    baseline = pipeline_tasks()
    for _ in range(D03_FAULT_ROUNDS):
        boundary.reset_hold(greeting=True)
        observation = {}
        async with freeswitch(tmp_path, boundary) as peer:
            task = asyncio.create_task(duplex_conversation(
                peer.bridge, *boundary.providers(), observation=observation, input_timeout_s=5))
            try:
                await asyncio.wait_for(boundary.blocked.wait(), 5)
                await until(lambda: peer.bridge.frames_out == 1)
                old = await peer.read_ws_into_fifo(1)
                assert old == expected_audio(OLD_NATIVE)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
                assert observation["termination_reason"] == "cancelled"
                assert peer.bridge.flushes == 1
                assert peer.discarded == old
                assert peer.drain_fifo() == b""
                await asyncio.wait_for(boundary.hold_finished.wait(), 3)
            finally:
                boundary.release.set()
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        await no_task_leaks(baseline)
    await no_task_leaks(baseline)
    print(f"\nD03 teardown: fault_rounds={D03_FAULT_ROUNDS}")


def test_d03_concurrent_admission_is_rejected(monkeypatch, isolated_repos):
    """Concurrency stays one: while a session is admitted, a second admission
    for another phone is refused before any originate/reservation happens."""
    from middleware import queue as qmod
    within_window = qmod.CallQueue.next_window(time.time())
    monkeypatch.setattr(qmod, "time", SimpleNamespace(time=lambda: within_window))
    queue = qmod.CallQueue()
    first = qmod.QueueItem(phone="79000000011")
    second = qmod.QueueItem(phone="79000000012")
    queue.admit_start(first, str(uuid4()))
    assert queue._current_item is first
    with pytest.raises(qmod.QueueRejected, match="concurrent_call_limit_reached"):
        queue.admit_start(second, str(uuid4()))
    assert queue._current_item is first
    assert not any(getattr(item, "session_uuid", None) for item in queue._queue)
    print("\nD03 admission: second concurrent admission rejected, slot unchanged")
