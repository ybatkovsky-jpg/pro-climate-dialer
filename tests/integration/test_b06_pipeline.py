"""B06: actual staged pipeline; only the external FS/model boundaries are emulated.

POSIX uses a real FIFO at the simulated FreeSWITCH playback boundary.
Windows exercises the same WebSocket and providers but has no POSIX FIFO.
No real calls, models, accounts or credentials.
"""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from types import SimpleNamespace
import threading
from uuid import uuid4

import aiohttp
from aiohttp import web
import numpy as np
import pytest
import pytest_asyncio

from core.duplex_conversation import duplex_conversation
from core.esl_client import PersistentFifoWriter
from core.freeswitch_media import MediaBridge, MediaTransportError
from core.ollama_streaming import OllamaStreamingLLM
from core.pcm_resampler import PCM24To8, TelephoneTTS
from core.qwen_omni_tts import QwenOmniStreamingTTS
from core.streaming_contracts import TELEPHONY_PCM, Recognition, SpokenDelta
from core.tone_streaming import ToneStreamingSTT
from scripts.local_voice_chat import device_resampler, convert_pcm

SILENCE = bytes(320)
VOICE = np.full(160, 4000, dtype="<i2").tobytes()
QUIET = np.full(160, 100, dtype="<i2").tobytes()
OLD_NATIVE = np.full(480, 1500, dtype="<i2").tobytes()
NEW_NATIVE = np.full(480, 9000, dtype="<i2").tobytes()


async def until(predicate, timeout=5):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(.001)


def is_proactor_accept(task):
    """Only Windows asyncio's actual accept coroutine, never a task-name filter.

    The deliberately running HTTP provider fixture replaces this listener
    task on each connection. User/provider/WS tasks, including unnamed ones,
    remain subject to the exact set-equality check.
    """
    if os.name != "nt":
        return False
    coro = task.get_coro()
    code = getattr(coro, "cr_code", None)
    frame = getattr(coro, "cr_frame", None)
    return bool(code is not None and frame is not None
                and frame.f_globals.get("__name__") == "asyncio.windows_events"
                and code.co_qualname == "IocpProactor.accept.<locals>.accept_coro")


def pipeline_tasks():
    return {task for task in asyncio.all_tasks() if not is_proactor_accept(task)}


async def no_task_leaks(baseline, *, timeout=3):
    # Let real HTTP/WS close callbacks finish, not merely hide provider tasks.
    deadline = asyncio.get_running_loop().time() + timeout
    while pipeline_tasks() - baseline and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(.005)
    leaked = pipeline_tasks() - baseline
    assert not leaked, [task.get_name() for task in leaked]
    assert pipeline_tasks() == baseline


class NativeSTT:
    """Only native inference is replaced; ToneStreamingSTT remains real."""
    CHUNK_SIZE = 2400

    def __init__(self):
        self.samples = []
        self.finalized = 0

    def forward(self, samples, state):
        assert samples.dtype == np.int32 and len(samples) == 2400
        self.samples.append(samples.copy())
        return [], (state or 0) + 1

    def finalize(self, state):
        self.finalized += 1
        return [SimpleNamespace(text="Кондиционер")], state


class ProviderBoundary:
    def __init__(self):
        self.llm_requests = []
        self.tts_requests = []
        self.hold_greeting = False
        self.hold_reply = False
        self.release = asyncio.Event()
        self.blocked = asyncio.Event()
        self.hold_finished = asyncio.Event()
        self.hold_finished.set()
        self.long_reply = False

    def reset_hold(self, *, greeting=False, reply=False):
        assert self.hold_finished.is_set(), "previous provider request not closed"
        self.hold_greeting, self.hold_reply = greeting, reply
        self.release = asyncio.Event()
        self.blocked = asyncio.Event()
        self.hold_finished = asyncio.Event()

    async def chat(self, request):
        payload = await request.json()
        self.llm_requests.append(payload)
        events = ([{"message": {"content": "Фраза. "}, "done": False}] * 70
                  if self.long_reply else [{"message": {"content": "Ответ."}, "done": False}])
        events.append({"message": {"content": "", "thinking": "never speak"}, "done": True})
        response = web.Response(body=b"".join(json.dumps(e).encode() + b"\n" for e in events),
                                content_type="application/x-ndjson")
        response.force_close()
        return response

    async def speech(self, request):
        payload = await request.json()
        self.tts_requests.append(payload)
        is_reply = payload["input"] in ("Ответ.", "Фраза.")
        data = NEW_NATIVE if is_reply else OLD_NATIVE
        should_hold = ((self.hold_reply if is_reply else self.hold_greeting)
                       and not self.blocked.is_set())
        if not should_hold:
            response = web.Response(body=data, content_type="audio/pcm")
            response.force_close()
            return response
        # Capture request-owned events; a later cycle must not replace them.
        release, blocked, finished = self.release, self.blocked, self.hold_finished
        response = web.StreamResponse(headers={"Content-Type": "audio/pcm"})
        response.force_close()
        try:
            await response.prepare(request)
            await response.write(data)
            blocked.set()
            await asyncio.wait_for(release.wait(), 10)
            # Old provider may have another chunk, but cancellation has closed
            # its stream. Never forward that chunk into the new generation.
            await response.write(data)
            await response.write_eof()
        except (ConnectionResetError, aiohttp.ClientConnectionError):
            pass
        finally:
            finished.set()
        return response

    def providers(self, native=None):
        native = native or NativeSTT()
        return (ToneStreamingSTT(native), OllamaStreamingLLM("fake", "test", base_url=self.url),
                TelephoneTTS(QwenOmniStreamingTTS("fake", "test", base_url=self.url)))


@pytest_asyncio.fixture
async def boundary():
    server = ProviderBoundary()
    app = web.Application()
    app.router.add_post("/api/chat", server.chat)
    app.router.add_post("/v1/audio/speech", server.speech)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    server.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    try:
        yield server
    finally:
        server.release.set()
        await runner.cleanup()
        assert not runner.sites
        assert not site._server.is_serving()


class FreeSwitchBoundary:
    """Simulated external peer; actual media bridge, WS and POSIX FIFO writer."""
    def __init__(self, http, directory, provider=None, capacity=50):
        self.http = http
        self.provider = provider
        self.commands = []
        self.peer = None
        self.bridge = MediaBridge(self, str(uuid4()), max_in_frames=capacity, timeout_s=5)
        self.writer = None
        self.reader = None
        self.fifo_buffer = bytearray()
        self.discarded = bytearray()
        if os.name == "posix":
            path = directory / (self.bridge.uuid + ".fifo")
            os.mkfifo(path, 0o600)
            self.reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            self.writer = PersistentFifoWriter(str(path))
        else:
            assert not hasattr(os, "mkfifo"), "non-POSIX FIFO contract changed"

    async def api(self, command):
        self.commands.append(command)
        if " start ws://" in command:
            url = command.split()[3]
            self.peer = await self.http.ws_connect(
                url, headers={"Authorization": "Bearer " + self.bridge.token})
        elif command.endswith(" break"):
            # External reader is stopped and drained before ACK. This emulates
            # the required FreeSWITCH flush contract, not its acoustic proof.
            self.discarded.extend(self.drain_fifo())
            if self.provider is not None:
                self.provider.release.set()
        return "+OK"

    async def read_ws_into_fifo(self, count):
        raw = bytearray()
        for _ in range(count):
            message = await self.peer.receive(timeout=5)
            assert message.type == aiohttp.WSMsgType.BINARY
            assert 0 < len(message.data) <= 320 and len(message.data) % 2 == 0
            raw.extend(message.data)
            if self.writer is not None:
                await self.writer.write(message.data)
            else:
                self.fifo_buffer.extend(message.data)
        return bytes(raw)

    def drain_fifo(self):
        if self.reader is None:
            data = bytes(self.fifo_buffer)
            self.fifo_buffer.clear()
            return data
        data = bytearray()
        while True:
            try:
                chunk = os.read(self.reader, 65536)
            except BlockingIOError:
                break
            if not chunk:
                break
            data.extend(chunk)
        return bytes(data)

    async def send(self, *frames):
        # Split arbitrary WS chunks without breaking PCM16 alignment.
        raw = b"".join(frames)
        await self.peer.send_bytes(raw[:80])
        if len(raw) > 80:
            await self.peer.send_bytes(raw[80:])

    async def send_processed(self, task, observation, *frames):
        """Drive a precise downstream queue, independent of OS timer granularity."""
        target = observation["input_frames_processed"] + len(frames)
        await self.send(*frames)
        await until(lambda: task.done() or observation["input_frames_processed"] >= target)
        assert observation["input_frames_processed"] >= target or task.done()

    async def close(self):
        try:
            if self.peer is not None:
                await self.peer.close()
            await self.bridge.close()
            # Do not let an ignored Windows accept task conceal a live
            # per-call listener: verify the actual listening socket closed.
            assert not self.bridge._runner.sites
            assert self.bridge._ws.closed
        finally:
            if self.writer is not None:
                await self.writer.close()
            if self.reader is not None:
                os.close(self.reader)
                self.reader = None


@asynccontextmanager
async def freeswitch(directory, provider=None, capacity=50):
    async with aiohttp.ClientSession() as http:
        peer = FreeSwitchBoundary(http, directory, provider, capacity)
        try:
            await peer.bridge.listen()
            await peer.bridge.start()
            yield peer
        finally:
            await peer.close()


def expected_audio(raw):
    converter = PCM24To8()
    return converter.feed(raw) + converter.finish()


@pytest.mark.asyncio
async def test_real_pipeline_100_sessions_to_fifo_no_drift_or_tasks(tmp_path, boundary):
    baseline = pipeline_tasks()
    input_samples = output_samples = expected_samples = 0
    for _ in range(100):
        native = NativeSTT()
        observation = {}
        before = len(boundary.tts_requests)
        async with freeswitch(tmp_path, boundary) as peer:
            task = asyncio.create_task(duplex_conversation(
                peer.bridge, *boundary.providers(native), max_turns=1,
                pause_frames=5, observation=observation, input_timeout_s=5))
            try:
                await until(lambda: observation.get("phase") == "idle")
                await peer.send(VOICE, VOICE, VOICE, *([SILENCE] * 5))
                # No extra PCM frame is needed to observe response completion.
                result = await asyncio.wait_for(task, 5)
                raw = await peer.read_ws_into_fifo(peer.bridge.frames_out)
                assert peer.drain_fifo() == raw
                requests = boundary.tts_requests[before:]
                assert requests[-1]["input"] == "Ответ."
                greeting_count = len(requests) - 1
                assert greeting_count >= 1
                expected = expected_audio(OLD_NATIVE * greeting_count) + expected_audio(NEW_NATIVE)
                assert raw == expected
                assert native.finalized == 1
                assert native.samples[0].tolist() == [0] * 2400
                captured = np.concatenate(native.samples[1:])
                np.testing.assert_array_equal(captured[:480], np.full(480, 4000))
                assert np.all(captured[480:] == 0)
                assert boundary.llm_requests[-1]["messages"][-1]["content"] == "Кондиционер"
                assert result["turns"] == 1 and result["termination_reason"] == "max_turns"
                assert observation["last_eos_frames"] == 5
                assert observation["stt_queue_overflows"] == 0
                assert len(observation["ttfa_samples_ms"]) == 1
                assert peer.bridge.input_overflows == 0
                input_samples += peer.bridge.frames_in * 160
                output_samples += len(raw) // 2
                expected_samples += len(expected) // 2
                peak = np.max(np.abs(np.frombuffer(raw, dtype="<i2").astype(np.int32)))
                assert 1000 < peak < 32767
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        await no_task_leaks(baseline)
    assert input_samples == 100 * 8 * 160
    assert output_samples == expected_samples
    assert len(boundary.llm_requests) == 100
    await no_task_leaks(baseline)


def test_actual_soxr_8_48_khz_roundtrip_100_cycles():
    total_in = total_48 = total_out = 0
    for i in range(100):
        count = 800 + i * 7
        t = np.arange(count) / 8000
        original = (10000 * np.sin(2 * np.pi * 1000 * t)).astype("<i2").tobytes()
        up = device_resampler(8000, 48000)
        high = b"".join(convert_pcm(up, original[j:j+318], last=j+318>=len(original))
                        for j in range(0, len(original), 318))
        down = device_resampler(48000, 8000)
        restored = b"".join(convert_pcm(down, high[j:j+958], last=j+958>=len(high))
                            for j in range(0, len(high), 958))
        assert len(high) == len(original) * 6
        assert len(restored) == len(original)
        for raw in (high, restored):
            samples = np.frombuffer(raw, dtype="<i2").astype(np.int32)
            assert 9000 < np.max(np.abs(samples)) < 32767
        total_in += count
        total_48 += len(high) // 2
        total_out += len(restored) // 2
    assert total_48 == total_in * 6
    assert total_out == total_in


@pytest.mark.asyncio
async def test_barge_in_flushes_old_fifo_before_new_response(tmp_path, boundary):
    boundary.reset_hold(greeting=True)
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, *boundary.providers(), max_turns=1, pause_frames=5,
            observation=observation, input_timeout_s=5))
        try:
            await asyncio.wait_for(boundary.blocked.wait(), 5)
            await until(lambda: peer.bridge.frames_out == 1)
            old = await peer.read_ws_into_fifo(1)
            assert old == expected_audio(OLD_NATIVE)
            # Deliberately leave old audio queued in the actual FIFO.
            await peer.send(VOICE, VOICE, VOICE, *([SILENCE] * 5))
            result = await asyncio.wait_for(task, 5)
            assert peer.discarded == old
            assert peer.bridge.flushes == 1
            assert result["pipeline_metrics"]["barge_in"] == 1
            assert peer.bridge.frames_out == 2
            new = await peer.read_ws_into_fifo(1)
            assert new == expected_audio(NEW_NATIVE)
            assert peer.drain_fifo() == new
            assert peer.drain_fifo() == b""
            assert boundary.llm_requests[-1]["messages"][-1]["content"] == "Кондиционер"
        finally:
            boundary.release.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancel_active_provider_and_restart_100_cycles(tmp_path, boundary):
    baseline = pipeline_tasks()
    for _ in range(100):
        boundary.reset_hold(greeting=True)
        observation = {}
        async with freeswitch(tmp_path, boundary) as peer:
            task = asyncio.create_task(duplex_conversation(
                peer.bridge, *boundary.providers(), observation=observation, input_timeout_s=5))
            try:
                await asyncio.wait_for(boundary.blocked.wait(), 5)
                await until(lambda: peer.bridge.frames_out == 1)
                old = await peer.read_ws_into_fifo(1)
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


@pytest.mark.asyncio
async def test_vad_requires_three_voiced_frames_and_exact_eos(tmp_path, boundary):
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, *boundary.providers(), max_turns=1, pause_frames=5,
            threshold_db=-38, observation=observation, input_timeout_s=5))
        try:
            await until(lambda: observation.get("phase") == "idle")
            await peer.send_processed(task, observation, VOICE, VOICE, QUIET, *([QUIET] * 4))
            assert observation["turns"] == 0
            await peer.send_processed(task, observation, VOICE, VOICE, VOICE, *([QUIET] * 4))
            assert observation["phase"] == "capture"
            assert observation["endpoint_count"] == 0
            await peer.send(QUIET)
            result = await asyncio.wait_for(task, 5)
            assert observation["last_eos_frames"] == 5
            assert result["pipeline_metrics"]["endpoint_count"] == 1
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_media_overflow_is_bounded_and_counted(tmp_path):
    async with freeswitch(tmp_path, capacity=4) as peer:
        await peer.send(*([VOICE] * 5))
        await asyncio.wait_for(peer.bridge.closed.wait(), 2)
        assert peer.bridge.input_queue_peak == 4
        assert peer.bridge.input_overflows == 1
        assert peer.bridge._queue.qsize() == 4
        with pytest.raises(MediaTransportError, match="media_input_overflow"):
            await peer.bridge.receive()


@pytest.mark.asyncio
async def test_slow_stt_fails_closed_at_fifty_frames(tmp_path, boundary):
    release = threading.Event()
    entered = threading.Event()
    finished = threading.Event()
    native = NativeSTT()
    def blocked(samples, state):
        entered.set()
        try:
            release.wait(10)
            return [], state
        finally:
            finished.set()
    native.forward = blocked
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, *boundary.providers(native), pause_frames=5, observation=observation,
            input_timeout_s=5))
        try:
            await until(lambda: observation.get("phase") == "idle")
            await peer.send(VOICE, VOICE, VOICE)
            await until(entered.is_set)
            # Feed slowly enough that the media queue isn't the bottleneck.
            for _ in range(6):
                if task.done():
                    break
                await peer.send_processed(task, observation, *([VOICE] * 10))
            with pytest.raises(BufferError, match="stt_input_overflow"):
                await asyncio.wait_for(task, 5)
            assert observation["stt_queue_peak"] == 50
            assert observation["stt_queue_overflows"] == 1
            assert observation["termination_reason"] == "stt_input_overflow"
            assert peer.bridge.input_overflows == 0
        finally:
            release.set()
            assert await asyncio.to_thread(finished.wait, 2)
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_slow_tts_applies_text_backpressure(tmp_path, boundary):
    boundary.long_reply = True
    boundary.reset_hold(reply=True)
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, *boundary.providers(), max_turns=1, pause_frames=5,
            observation=observation, input_timeout_s=5))
        try:
            await until(lambda: observation.get("phase") == "idle")
            await peer.send(VOICE, VOICE, VOICE, *([SILENCE] * 5))
            await asyncio.wait_for(boundary.blocked.wait(), 5)
            await until(lambda: observation["text_backpressure_waits"] > 0)
            assert observation["text_queue_peak"] == 32
            boundary.release.set()
            result = await asyncio.wait_for(task, 5)
            assert result["pipeline_metrics"]["text_queue_peak"] == 32
            assert len([r for r in boundary.tts_requests if r["input"] == "Фраза."]) == 70
            assert result["termination_reason"] == "max_turns"
        finally:
            boundary.release.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_stt_finalization_timeout_without_more_input(tmp_path, boundary):
    release = threading.Event()
    finished = threading.Event()
    native = NativeSTT()
    def blocked(state):
        try:
            release.wait(5)
            return [], state
        finally:
            finished.set()
    native.finalize = blocked
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        stt, llm, tts = boundary.providers(native)
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, stt, llm, tts, pause_frames=5, observation=observation,
            stt_timeout_s=.5, input_timeout_s=5))
        try:
            await until(lambda: observation.get("phase") == "idle")
            await peer.send(VOICE, VOICE, VOICE, *([SILENCE] * 5))
            with pytest.raises(TimeoutError, match="stt_turn_timeout"):
                await asyncio.wait_for(task, 3)
            assert observation["termination_reason"] == "stt_turn_timeout"
            assert stt._quarantined
            assert not boundary.llm_requests
        finally:
            release.set()
            assert await asyncio.to_thread(finished.wait, 2)
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_missing_media_has_explicit_timeout(tmp_path, boundary):
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        with pytest.raises(TimeoutError, match="media_input_timeout"):
            await duplex_conversation(peer.bridge, *boundary.providers(),
                                      observation=observation, input_timeout_s=.25)
        assert observation["termination_reason"] == "media_input_timeout"


@pytest.mark.asyncio
async def test_maximum_utterance_has_explicit_failure_not_partial_reply(tmp_path, boundary):
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, *boundary.providers(), pause_frames=5, max_frames=100,
            observation=observation, input_timeout_s=5))
        try:
            await until(lambda: observation.get("phase") == "idle")
            for _ in range(10):
                # Exercise the utterance limit, not an accidental WS/STT
                # overflow caused by Windows scheduler coalescing batches.
                await until(lambda: task.done() or observation["stt_queue_depth"] <= 10)
                if task.done():
                    break
                await peer.send_processed(task, observation, *([VOICE] * 10))
            with pytest.raises(TimeoutError, match="utterance_limit"):
                await asyncio.wait_for(task, 5)
            assert observation["termination_reason"] == "utterance_limit"
            assert observation["endpoint_count"] == 0
            assert observation["stt_queue_overflows"] == 0
            assert observation["input_frames_processed"] == 100
            assert peer.bridge.input_overflows == 0
            assert not boundary.llm_requests
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_flush_rejection_never_starts_new_response(tmp_path, boundary, monkeypatch):
    boundary.reset_hold(greeting=True)
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        original = peer.api
        async def reject_break(command):
            if command.endswith(" break"):
                peer.commands.append(command)
                boundary.release.set()
                return "+OKmalformed"
            return await original(command)
        monkeypatch.setattr(peer, "api", reject_break)
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, *boundary.providers(), max_turns=1, pause_frames=5,
            observation=observation, input_timeout_s=5))
        try:
            await asyncio.wait_for(boundary.blocked.wait(), 5)
            await until(lambda: peer.bridge.frames_out == 1)
            await peer.read_ws_into_fifo(1)
            await peer.send(VOICE, VOICE, VOICE, *([SILENCE] * 5))
            with pytest.raises(ExceptionGroup) as exc:
                await asyncio.wait_for(task, 5)
            assert "FreeSWITCH media command rejected" in str(exc.value.exceptions)
            assert peer.bridge.closed.is_set()
            assert observation["turns"] == 0
            assert not boundary.llm_requests
            assert peer.bridge.flushes == 0
        finally:
            boundary.release.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["utterance_limit", "stt_turn_timeout"])
async def test_explicit_turn_failure_survives_transport_loss_during_cleanup(tmp_path, boundary, reason):
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        class STTBoundary:
            input_format = TELEPHONY_PCM
            async def recognize(self, audio):
                try:
                    async for _ in audio:
                        pass
                    await asyncio.Event().wait()
                    if False:
                        yield Recognition("", True)
                finally:
                    # Deliberately adversarial provider finalizer: transport
                    # disappears exactly as the primary turn is cancelled.
                    peer.bridge.closed.set()
                    if reason == "stt_turn_timeout":
                        # Give the reader an opportunity to report closure
                        # before the timed-out provider completes teardown.
                        await asyncio.sleep(.05)
                    raise ConnectionError("media closed")
        _, llm, tts = boundary.providers()
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, STTBoundary(), llm, tts, pause_frames=5, max_frames=100,
            stt_timeout_s=.5 if reason == "stt_turn_timeout" else 15,
            observation=observation, input_timeout_s=5))
        try:
            await until(lambda: observation.get("phase") == "idle")
            if reason == "stt_turn_timeout":
                await peer.send_processed(task, observation, VOICE, VOICE, VOICE, *([SILENCE] * 5))
            else:
                for _ in range(10):
                    await until(lambda: task.done() or observation["stt_queue_depth"] <= 10)
                    if task.done():
                        break
                    await peer.send_processed(task, observation, *([VOICE] * 10))
            with pytest.raises(TimeoutError, match="^" + reason + "$") as caught:
                await asyncio.wait_for(task, 5)
            assert str(caught.value) == reason
            assert caught.value.args == (reason,)
            assert not getattr(caught.value, "__notes__", [])
            assert caught.value.secondary_errors
            assert observation["termination_reason"] == reason
            assert peer.bridge.closed.is_set()
            assert not boundary.llm_requests
            assert peer.bridge.input_overflows == 0
            if reason == "utterance_limit":
                assert observation["input_frames_processed"] == 100
                assert "ConnectionError" in observation["cleanup_errors"]
                assert {"operation": "pipeline_cleanup", "type": "ConnectionError"} in caught.value.secondary_errors
            else:
                assert isinstance(caught.value.__cause__, ConnectionError)
                assert any(item["operation"] in ("stt_deadline_teardown", "concurrent_transport_failure")
                           and item["type"] in ("ConnectionError", "MediaTransportError")
                           for item in caught.value.secondary_errors)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_media_input_deadline_survives_close_in_receive_finalizer(tmp_path, boundary, monkeypatch):
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        receive = peer.bridge.receive
        async def close_on_cancel():
            try:
                return await receive()
            except asyncio.CancelledError:
                peer.bridge.closed.set()
                raise ConnectionError("media closed")
        monkeypatch.setattr(peer.bridge, "receive", close_on_cancel)
        with pytest.raises(TimeoutError, match="^media_input_timeout$") as caught:
            await duplex_conversation(peer.bridge, *boundary.providers(),
                                      observation=observation, input_timeout_s=.5)
        assert str(caught.value) == "media_input_timeout"
        assert caught.value.args == ("media_input_timeout",)
        assert not getattr(caught.value, "__notes__", [])
        assert {"operation": "media_deadline_teardown", "type": "ConnectionError"} in caught.value.secondary_errors
        assert observation["termination_reason"] == "media_input_timeout"
        assert isinstance(caught.value.__cause__, ConnectionError)
        assert peer.bridge.closed.is_set()
        assert not boundary.llm_requests


@pytest.mark.asyncio
async def test_early_remote_close_is_not_invented_utterance_timeout(tmp_path, boundary):
    observation = {}
    async with freeswitch(tmp_path, boundary) as peer:
        task = asyncio.create_task(duplex_conversation(
            peer.bridge, *boundary.providers(), max_frames=100, pause_frames=5,
            observation=observation, input_timeout_s=5))
        try:
            await until(lambda: observation.get("phase") == "idle")
            await peer.send_processed(task, observation, VOICE, VOICE, VOICE)
            await peer.peer.close()
            with pytest.raises(MediaTransportError, match="^media_closed$"):
                await asyncio.wait_for(task, 3)
            assert observation["termination_reason"] == "media_closed"
            assert observation["input_frames_processed"] == 3
            assert not boundary.llm_requests
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_leak_check_detects_unnamed_and_named_application_tasks():
    baseline = pipeline_tasks()
    # These are actual suspended application tasks. A name such as Task-61
    # (or even the internal coroutine's name) must not evade detection.
    tasks = [
        asyncio.create_task(asyncio.Event().wait(), name="Task-61"),
        asyncio.create_task(asyncio.Event().wait(), name="voice-response"),
        asyncio.create_task(asyncio.Event().wait(), name="IocpProactor.accept.<locals>.accept_coro"),
    ]
    try:
        assert set(tasks) <= pipeline_tasks() - baseline
        with pytest.raises(AssertionError) as caught:
            await no_task_leaks(baseline, timeout=0)
        for task in tasks:
            assert task.get_name() in str(caught.value)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    await no_task_leaks(baseline)


@pytest.mark.asyncio
async def test_playback_secondary_failure_does_not_change_primary_message():
    from core.streaming_turn import stream_turn
    class LLM:
        async def generate(self, transcript):
            yield SpokenDelta("test")
    class TTS:
        output_format = TELEPHONY_PCM
        async def synthesize(self, text):
            async for _ in text:
                yield b"a"  # invalid truncated PCM sample
    class Sink:
        input_format = TELEPHONY_PCM
        async def write(self, pcm):
            raise AssertionError("invalid PCM must not reach sink")
        async def flush(self):
            raise ConnectionError("media closed")
    with pytest.raises(ValueError, match="^truncated PCM sample$") as caught:
        await stream_turn(LLM(), TTS(), Sink(), "test")
    assert str(caught.value) == "truncated PCM sample"
    assert caught.value.args == ("truncated PCM sample",)
    assert caught.value.secondary_errors == [
        {"operation": "playback_flush", "type": "ConnectionError"}]
    assert not getattr(caught.value, "__notes__", [])
