"""Offline regression tests: no cloud credentials, SIP trunk or paid calls."""
import asyncio
import json
import os
import tempfile
import stat
import unittest
from unittest.mock import AsyncMock, patch

from core.esl_client import ESLClient, ESLMessage, PersistentFifoWriter
from core.call_handler import CallHandler, CallConfig, CallState
from core.audio_playback import AudioPlayback, PlaybackOverflow
from core.realtime_client import YandexRealtimeClient


class VoiceStabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_event_callback_can_receive_command_reply(self):
        client = ESLClient()
        client._running = True
        client._reader = asyncio.StreamReader()
        event = ESLMessage()
        event.content_type = "text/event-plain"
        event.body = "Event-Name: CHANNEL_ANSWER\nUnique-ID: test-call"
        reply = ESLMessage()
        reply.content_type = "api/response"
        reply.body = "+OK"
        finished = asyncio.Event()
        requested = asyncio.Event()
        async def send(command):
            requested.set()
        client._send_command = send
        async def callback(data):
            result = await client._send_api("test")
            self.assertIs(result, reply)
            finished.set()
        client.on("CHANNEL_ANSWER", callback)
        messages = iter([event, reply, None])
        async def read(reader):
            value = next(messages)
            if value is reply:
                await requested.wait()
            return value
        with patch("core.esl_client._read_esl_message", side_effect=read):
            await asyncio.wait_for(client._reader_loop(), timeout=1)
            await asyncio.wait_for(finished.wait(), timeout=1)
            await asyncio.sleep(0)
        self.assertFalse(client._event_tasks)

    async def test_first_response_delivered(self):
        client = YandexRealtimeClient()
        callback = AsyncMock()
        client.on_intent(callback)
        await client._handle_text_message(json.dumps({
            "type": "response.text", "data": {"text": "[INTENT:question] Test"}
        }))
        callback.assert_awaited_once()
        self.assertIsNotNone(client.state.first_response_at)

    async def test_first_audio_delivered(self):
        client = YandexRealtimeClient()
        callback = AsyncMock()
        client.on_audio(callback)
        await client._handle_binary_message(b"\x00\x00" * 160)
        callback.assert_awaited_once()
        self.assertEqual(client.state.audio_chunks_received, 1)
        self.assertIsNotNone(client.state.first_audio_sent_at)
        await client._handle_text_message('{"type":"response.end"}')
        self.assertFalse(client.state.is_speaking)

    async def test_disconnect_from_receive_task(self):
        client = YandexRealtimeClient()
        client._recv_task = asyncio.current_task()
        await client.disconnect()
        self.assertIsNone(client._recv_task)
        self.assertFalse(client.state.is_connected)


class PlaybackTests(unittest.IsolatedAsyncioTestCase):
    async def test_order_and_accounting(self):
        received = []
        async def sink(pcm):
            received.append(pcm)
        player = AudioPlayback(sink, max_bytes=16)
        player.start()
        self.addAsyncCleanup(player.close)
        for frame in (b"aa", b"bb", b"cc"):
            player.submit(frame)
        await asyncio.wait_for(player.queue.join(), 1)
        self.assertEqual(received, [b"aa", b"bb", b"cc"])
        self.assertEqual(player.pending_bytes, 0)
        self.assertEqual(player.delivered_bytes, 6)
        self.assertEqual(player.peak_bytes, 6)

    async def test_overflow_is_bounded(self):
        player = AudioPlayback(AsyncMock(), max_bytes=4)
        player.start()
        self.addAsyncCleanup(player.close)
        player.submit(b"abcd")
        with self.assertRaises(PlaybackOverflow):
            player.submit(b"ef")
        self.assertEqual(player.pending_bytes, 4)
        self.assertEqual(player.overflows, 1)

    async def test_interrupt_and_resume(self):
        entered = asyncio.Event()
        stopped = asyncio.Event()
        received = []
        async def sink(pcm):
            if pcm == b"aa":
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()
            else:
                received.append(pcm)
        player = AudioPlayback(sink)
        player.start()
        self.addAsyncCleanup(player.close)
        player.submit(b"aa")
        player.submit(b"bb")
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.wait_for(player.interrupt(), 1)
        await asyncio.wait_for(player.queue.join(), 1)
        self.assertTrue(stopped.is_set())
        self.assertEqual(player.pending_bytes, 0)
        self.assertEqual(player.discarded_bytes, 4)
        player.submit(b"cc")
        await asyncio.wait_for(player.queue.join(), 1)
        self.assertEqual(received, [b"cc"])
        self.assertFalse(player.failed)

    async def test_timeout_marks_failure(self):
        async def sink(pcm):
            await asyncio.Event().wait()
        player = AudioPlayback(sink, timeout=0.01)
        player.start()
        self.addAsyncCleanup(player.close)
        player.submit(b"aa")
        player.submit(b"bb")
        await asyncio.wait_for(player.task, 1)
        self.assertTrue(player.failed)
        self.assertEqual(player.pending_bytes, 0)
        with self.assertRaises(PlaybackOverflow):
            player.submit(b"cc")

    async def test_network_callback_not_blocked_by_playback(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        async def sink(pcm):
            entered.set()
            await release.wait()
        client = YandexRealtimeClient()
        client._playback = AudioPlayback(sink)
        client._playback.start()
        self.addAsyncCleanup(client.disconnect)
        await asyncio.wait_for(client._handle_binary_message(b"aa"), 1)
        await asyncio.wait_for(entered.wait(), 1)
        callback = AsyncMock()
        client.on_transcript(callback)
        await asyncio.wait_for(client._handle_text_message(json.dumps({
            "type": "transcript.final", "data": {"text": "Test"}
        })), 1)
        callback.assert_awaited_once()
        release.set()
        await asyncio.wait_for(client._playback.queue.join(), 1)

    async def test_invalid_pcm_rejected(self):
        player = AudioPlayback(AsyncMock())
        player.start()
        self.addAsyncCleanup(player.close)
        with self.assertRaises(ValueError):
            player.submit(b"a")
        self.assertEqual(player.pending_bytes, 0)


class FifoTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_fifo_preserves_pcm(self):
        client = ESLClient()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "audio")
            os.mkfifo(path)
            reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            try:
                pcm = bytes(range(256)) * 5
                await client.stream_pcm_to_fifo(path, pcm)
                self.assertEqual(os.read(reader, 4096), pcm)
            finally:
                os.close(reader)

    async def test_partial_writes_are_retried(self):
        client = ESLClient()
        recorded = bytearray()
        def write(fd, data):
            count = min(2, len(data))
            recorded.extend(data[:count])
            return count
        with patch("core.esl_client.os.open", return_value=123), \
             patch("core.esl_client.os.fstat", return_value=type("Stat", (), {"st_mode": stat.S_IFIFO})()), \
             patch("core.esl_client.os.write", side_effect=write), \
             patch("core.esl_client.os.close") as close:
            await client.stream_pcm_to_fifo("audio", b"abcdefgh", chunk_size=4)
            self.assertEqual(recorded, b"abcdefgh")
            close.assert_called_once_with(123)

    async def test_backpressure_recovers(self):
        client = ESLClient()
        with patch("core.esl_client.os.open", return_value=123), \
             patch("core.esl_client.os.fstat", return_value=type("Stat", (), {"st_mode": stat.S_IFIFO})()), \
             patch("core.esl_client.os.write", side_effect=[BlockingIOError(), 4]) as write, \
             patch("core.esl_client.os.close"):
            await client.stream_pcm_to_fifo("audio", b"abcd")
            self.assertEqual(write.call_count, 2)

    async def test_backpressure_timeout_closes_descriptor(self):
        client = ESLClient()
        with patch("core.esl_client.os.open", return_value=123), \
             patch("core.esl_client.os.fstat", return_value=type("Stat", (), {"st_mode": stat.S_IFIFO})()), \
             patch("core.esl_client.os.write", side_effect=BlockingIOError()), \
             patch("core.esl_client.os.close") as close:
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(client.stream_pcm_to_fifo("audio", b"abcd"), 1)
            close.assert_called_once_with(123)

    async def test_missing_reader_is_not_silent_success(self):
        client = ESLClient()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "audio")
            os.mkfifo(path)
            with self.assertRaises(OSError):
                await client.stream_pcm_to_fifo(path, b"abcd")

    async def test_ordinary_file_is_rejected(self):
        client = ESLClient()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "audio")
            with open(path, "wb") as file:
                file.write(b"unchanged")
            with self.assertRaises(OSError):
                await client.stream_pcm_to_fifo(path, b"abcd")
            with open(path, "rb") as file:
                self.assertEqual(file.read(), b"unchanged")


class CallLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_persistent_fifo_remains_open_between_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "audio")
            os.mkfifo(path)
            reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            writer = PersistentFifoWriter(path)
            try:
                await writer.write(b"abcd")
                fd = writer._fd
                self.assertEqual(os.read(reader, 4), b"abcd")
                with self.assertRaises(BlockingIOError):
                    os.read(reader, 4)
                await writer.write(b"efgh")
                self.assertEqual(writer._fd, fd)
                self.assertEqual(os.read(reader, 4), b"efgh")
                await writer.close()
                self.assertEqual(os.read(reader, 4), b"")
                await writer.close()
                with self.assertRaises(RuntimeError):
                    await writer.write(b"ijkl")
            finally:
                await writer.close()
                os.close(reader)

    async def test_call_cleanup_once_preserves_failed_state(self):
        call = CallHandler(CallConfig(record=False))
        call._state = CallState.FAILED
        call.metrics.outcome = "technical_failure"
        call._fifo_writer = AsyncMock()
        writer = call._fifo_writer
        call._realtime = AsyncMock()
        realtime = call._realtime
        done = AsyncMock()
        call.on_complete(done)
        await asyncio.gather(call._cleanup(), call._cleanup())
        self.assertEqual(call.state, CallState.FAILED)
        writer.close.assert_awaited_once()
        realtime.disconnect.assert_awaited_once()
        done.assert_awaited_once()

    async def test_missing_fifo_raises(self):
        call = CallHandler(CallConfig(record=False))
        with self.assertRaises(RuntimeError):
            await call._handle_tts_audio(b"ab")

    async def test_sink_failure_notifies_without_new_frame(self):
        from unittest.mock import MagicMock
        client = YandexRealtimeClient()
        entered = asyncio.Event()
        async def receive():
            entered.set()
            await asyncio.Event().wait()
        async def sink(pcm):
            raise OSError("test sink failure")
        client._ws = MagicMock(closed=False)
        client._ws.receive = receive
        client._ws.close = AsyncMock()
        client._running = True
        client._playback = AudioPlayback(sink)
        client._playback.start()
        client._playback.task.add_done_callback(client._playback_finished)
        callback = AsyncMock()
        client.on_error(callback)
        client._recv_task = asyncio.create_task(client._recv_loop())
        self.addAsyncCleanup(client.disconnect)
        await asyncio.wait_for(entered.wait(), 1)
        client._playback.submit(b"ab")
        await asyncio.wait_for(client._recv_task, 1)
        callback.assert_awaited_once_with("audio_playback_failed")
        self.assertFalse(client.is_connected)

    async def test_local_playback_error_does_not_reconnect(self):
        call = CallHandler(CallConfig(record=False))
        call._realtime = AsyncMock()
        call._initiate_hangup = AsyncMock()
        await call._handle_yandex_error("audio_playback_failed")
        call._realtime.reconnect.assert_not_awaited()
        call._initiate_hangup.assert_awaited_once_with("audio_playback_failed")
        self.assertEqual(call.metrics.outcome, "technical_failure")


class CircuitProtectionTests(unittest.TestCase):
    def test_pause_survives_restart_and_manual_reset(self):
        from middleware.queue import CallQueue, QueueItem
        from middleware.circuit_store import CircuitStore
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "circuit.db")
            queue = CallQueue(CircuitStore(path))
            self.assertTrue(queue.paused)
            queue.restore_circuit()
            self.assertFalse(queue.paused)
            for _ in range(3):
                queue.record_technical_failure()
            self.assertTrue(queue.paused)
            restored = CallQueue(CircuitStore(path))
            restored.restore_circuit()
            self.assertTrue(restored.paused)
            self.assertEqual(restored.stats["consecutive_technical_failures"], 3)
            # Real consent DB is required for queue admission even in a paused circuit test.
            from middleware.models import init_db
            init_db(path)
            with patch("middleware.database.DB_PATH", path):
                restored.add(QueueItem(phone="79000000001"))
            self.assertIsNone(restored.get_next())
            restored.record_healthy_call()
            self.assertTrue(restored.paused)
            restored.resume_after_operator_check()
            again = CallQueue(CircuitStore(path))
            again.restore_circuit()
            self.assertFalse(again.paused)
            self.assertEqual(again.stats["consecutive_technical_failures"], 0)

    def test_healthy_call_resets_untripped_counter(self):
        from middleware.queue import CallQueue
        queue = CallQueue()
        queue.record_technical_failure()
        queue.record_technical_failure()
        queue.record_healthy_call()
        queue.record_technical_failure()
        self.assertFalse(queue.paused)
        self.assertEqual(queue.stats["consecutive_technical_failures"], 1)

    def test_restore_failure_blocks_outbound(self):
        from middleware.queue import CallQueue
        from unittest.mock import Mock
        store = Mock()
        store.load.side_effect = OSError("database unavailable")
        queue = CallQueue(store)
        queue.restore_circuit()
        self.assertTrue(queue.paused)
        self.assertEqual(queue.stats["paused_reason"], "circuit_storage_unavailable")
        self.assertIsNone(queue.get_next())

    def test_missing_crm_storage_preserves_circuit_status(self):
        from middleware.queue import CallQueue
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing" / "state.db"
            queue = CallQueue()
            with patch("middleware.database.DB_PATH", str(path)):
                stats = queue.stats
            self.assertFalse(stats["paused"])
            self.assertTrue(stats["crm"]["storage_error"])
            self.assertIsNone(stats["crm"]["failures"])
            self.assertFalse(path.parent.exists())

    def test_failed_write_blocks_and_prevents_resume(self):
        from middleware.queue import CallQueue
        from unittest.mock import Mock
        store = Mock()
        store.load.return_value = (0, None)
        store.save.side_effect = OSError("disk unavailable")
        queue = CallQueue(store)
        queue.restore_circuit()
        queue.record_technical_failure()
        self.assertTrue(queue.paused)
        with self.assertRaises(RuntimeError):
            queue.resume_after_operator_check()
        self.assertTrue(queue.paused)

    def test_no_retry_after_technical_failure(self):
        from middleware.queue import CallQueue, QueueItem, QueueItemStatus
        queue = CallQueue()
        item = QueueItem(phone="test", attempt=1, status=QueueItemStatus.IN_PROGRESS)
        queue._current_item = item
        queue.mark_failed("test", reason="audio", retry=False)
        self.assertEqual(queue.size, 0)
        self.assertIsNone(queue.current_item)
        self.assertEqual(item.status, QueueItemStatus.FAILED)


class LatencyDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_percentiles_nearest_rank(self):
        from core.latency_metrics import LatencySamples
        samples = LatencySamples()
        for value in range(1, 101):
            samples.add(value)
        self.assertEqual(samples.summary(), {
            "count": 100, "sample_count": 100, "p50_ms": 50,
            "p95_ms": 95, "p99_ms": 99, "max_ms": 100,
        })

    async def test_empty_percentiles(self):
        from core.latency_metrics import LatencySamples
        summary = LatencySamples().summary()
        self.assertEqual(summary["count"], 0)
        self.assertIsNone(summary["p95_ms"])

    async def test_bounded_samples(self):
        from core.latency_metrics import LatencySamples
        samples = LatencySamples(3)
        for value in [100, 1, 2, 3]:
            samples.add(value)
        self.assertEqual(samples.summary()["count"], 4)
        self.assertEqual(samples.summary()["sample_count"], 3)
        self.assertEqual(samples.summary()["max_ms"], 3)

    async def test_reject_invalid_latencies(self):
        from core.latency_metrics import LatencySamples
        samples = LatencySamples()
        for value in [float("inf"), float("nan"), -1]:
            with self.assertRaises(ValueError):
                samples.add(value)
        self.assertEqual(samples.count, 0)

    async def test_provider_text_and_audio_are_separate(self):
        client = YandexRealtimeClient()
        client.state.session_started_monotonic = 100
        with patch("core.realtime_client.time.monotonic", return_value=100.25):
            await client._handle_text_message(json.dumps({"type": "response.text", "data": {"text": "test"}}))
        self.assertAlmostEqual(client.state.first_text_ms, 250)
        self.assertIsNone(client.state.ttfa_ms)
        with patch("core.realtime_client.time.monotonic", return_value=100.75):
            await client._handle_binary_message(b"ab")
        self.assertAlmostEqual(client.state.ttfa_ms, 750)

    async def test_speech_end_counts_one_audio_event(self):
        client = YandexRealtimeClient()
        with patch("core.realtime_client.time.monotonic", return_value=100):
            await client._handle_text_message('{"type":"speech.end"}')
        with patch("core.realtime_client.time.monotonic", return_value=100.5):
            await client._handle_binary_message(b"ab")
            await client._handle_binary_message(b"cd")
        summary = client.metrics_summary()["speech_end_to_next_provider_audio"]
        self.assertEqual(summary["count"], 1)
        self.assertAlmostEqual(summary["p95_ms"], 500)

    async def test_empty_pcm_does_not_record_first_audio(self):
        client = YandexRealtimeClient()
        await client._handle_binary_message(b"")
        self.assertIsNone(client.state.first_audio_sent_at)
        self.assertEqual(client.state.audio_chunks_received, 0)

    async def test_report_survives_disconnect(self):
        client = YandexRealtimeClient()
        sink = AsyncMock()
        player = AudioPlayback(sink)
        client._playback = player
        player.start()
        player.submit(b"ab")
        await asyncio.wait_for(player.queue.join(), 1)
        await client.disconnect()
        summary = client.metrics_summary()["playback"]
        self.assertEqual(summary["completed_frame_bytes"], 2)
        self.assertEqual(summary["queue_wait"]["count"], 1)
        self.assertEqual(summary["sink_duration"]["count"], 1)
        self.assertIsNone(client._playback)
        await client.disconnect()
        self.assertEqual(client.metrics_summary()["playback"], summary)

    async def test_batched_pcm_load_preserves_order(self):
        received = []
        async def sink(pcm):
            received.append(int.from_bytes(pcm, "little"))
        player = AudioPlayback(sink, max_bytes=64000)
        player.start()
        try:
            for start in range(0, 10000, 100):
                for i in range(start, start + 100):
                    player.submit(i.to_bytes(4, "little"))
                await asyncio.wait_for(player.queue.join(), 2)
            self.assertEqual(received, list(range(10000)))
            self.assertEqual(player.pending_bytes, 0)
            self.assertEqual(player.delivered_bytes, 40000)
            self.assertEqual(player.overflows, 0)
            self.assertFalse(player.failed)
            self.assertEqual(player.queue_wait.summary()["count"], 10000)
            self.assertEqual(player.queue_wait.summary()["sample_count"], 4096)
        finally:
            await player.close()

    async def test_cleanup_keeps_provider_diagnostics(self):
        call = CallHandler(CallConfig(record=False))
        client = YandexRealtimeClient()
        client.state.ttfa_ms = 250
        call._realtime = client
        await call._cleanup()
        self.assertEqual(call.metrics.ttfa_ms, 250)
        self.assertEqual(call.metrics.diagnostics["first_provider_audio_ms"], 250)
        self.assertIsNone(call._realtime)


class AudioStressTests(unittest.IsolatedAsyncioTestCase):
    async def test_hundred_interruptions_then_recovery(self):
        entered = asyncio.Event()
        delivered = []
        async def sink(pcm):
            if pcm == b"ab":
                entered.set()
                await asyncio.Event().wait()
            else:
                delivered.append(pcm)
        player = AudioPlayback(sink)
        player.start()
        try:
            for i in range(100):
                entered.clear()
                player.submit(b"ab")
                await asyncio.wait_for(entered.wait(), 1)
                player.submit(b"cd")
                await asyncio.wait_for(player.interrupt(), 1)
                await asyncio.wait_for(player.queue.join(), 1)
                self.assertEqual(player.pending_bytes, 0)
                player.submit(b"ef")
                await asyncio.wait_for(player.queue.join(), 1)
                self.assertFalse(player.failed)
            self.assertEqual(delivered, [b"ef"] * 100)
            self.assertEqual(player.interruptions, 100)
            self.assertEqual(player.discarded_bytes, 400)
            self.assertEqual(player.delivered_bytes, 200)
        finally:
            await player.close()

    async def test_hundred_sessions_release_worker(self):
        for _ in range(100):
            entered = asyncio.Event()
            exited = asyncio.Event()
            async def sink(pcm):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    exited.set()
            player = AudioPlayback(sink)
            player.start()
            worker = player.task
            player.submit(b"ab")
            player.submit(b"cd")
            await asyncio.wait_for(entered.wait(), 1)
            await asyncio.wait_for(player.close(), 1)
            self.assertTrue(exited.is_set())
            self.assertTrue(worker.done())
            self.assertIsNone(player.task)
            self.assertEqual(player.pending_bytes, 0)
            self.assertIsNone(player._active)
            self.assertTrue(player.queue.empty())

    async def test_100k_pcm_frames_preserve_order(self):
        expected = 0
        async def sink(pcm):
            nonlocal expected
            if int.from_bytes(pcm[:4], "little") != expected:
                raise RuntimeError("frame order violated")
            expected += 1
        player = AudioPlayback(sink)
        player.start()
        try:
            for start in range(0, 100000, 100):
                for i in range(start, start + 100):
                    player.submit(i.to_bytes(4, "little") + bytes(316))
                await asyncio.wait_for(player.queue.join(), 5)
                self.assertFalse(player.failed)
            self.assertEqual(expected, 100000)
            self.assertEqual(player.delivered_bytes, 32000000)
            self.assertEqual(player.pending_bytes, 0)
            self.assertEqual(player.overflows, 0)
            self.assertEqual(player.discarded_bytes, 0)
        finally:
            await player.close()


class TransportFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_server_close_notifies_once(self):
        import aiohttp
        from unittest.mock import MagicMock
        client = YandexRealtimeClient()
        client._ws = MagicMock(closed=False)
        client._ws.receive = AsyncMock(return_value=MagicMock(type=aiohttp.WSMsgType.CLOSED))
        client._running = True
        client.state.is_connected = True
        callback = AsyncMock()
        client.on_error(callback)
        await asyncio.wait_for(client._recv_loop(), 1)
        callback.assert_awaited_once_with("websocket_disconnected")
        self.assertFalse(client.is_connected)

    async def test_receive_exception_does_not_loop(self):
        from unittest.mock import MagicMock
        client = YandexRealtimeClient()
        client._ws = MagicMock(closed=False)
        client._ws.receive = AsyncMock(side_effect=ConnectionError("test"))
        client._running = True
        callback = AsyncMock()
        client.on_error(callback)
        await asyncio.wait_for(client._recv_loop(), 1)
        client._ws.receive.assert_awaited_once()
        callback.assert_awaited_once_with("websocket_disconnected")

    async def test_closed_socket_rejects_configuration(self):
        client = YandexRealtimeClient()
        with self.assertRaises(ConnectionError):
            await client._send_config()
        self.assertFalse(client.is_connected)

    async def test_transport_failure_never_reconnects(self):
        call = CallHandler(CallConfig(record=False))
        call._realtime = AsyncMock()
        call._session_uuid = "test-call"
        call._running = True
        with patch("core.call_handler.esl_client.hangup", new=AsyncMock(return_value=True)) as hangup:
            await call._handle_yandex_error("websocket_disconnected")
            await call._handle_yandex_error("websocket_disconnected")
            hangup.assert_awaited_once_with("test-call")
        call._realtime.reconnect.assert_not_awaited()
        self.assertFalse(call._running)
        self.assertEqual(call.metrics.outcome, "technical_failure")

    async def test_transfer_ack_does_not_hangup(self):
        call = CallHandler(CallConfig(record=False, transfer_target="100"))
        call._session_uuid = "test-call"
        call._running = True
        with patch("core.call_handler.esl_client.transfer", new=AsyncMock(return_value=True)) as transfer, patch("core.call_handler.esl_client.hangup", new=AsyncMock()) as hangup:
            await call._initiate_transfer()
            transfer.assert_awaited_once_with("test-call", "100")
            hangup.assert_not_awaited()
        self.assertEqual(call.metrics.outcome, "transfer")
        self.assertFalse(call._running)

    async def test_transfer_rejected_is_technical_failure(self):
        call = CallHandler(CallConfig(record=False, transfer_target="100"))
        call._session_uuid = "test-call"
        with patch("core.call_handler.esl_client.transfer", new=AsyncMock(return_value=False)), patch("core.call_handler.esl_client.hangup", new=AsyncMock(return_value=True)) as hangup:
            await call._initiate_transfer()
            hangup.assert_awaited_once_with("test-call")
        self.assertEqual(call.metrics.outcome, "technical_failure")
        self.assertEqual(call.metrics.hangup_cause, "transfer_failed")

    async def test_hangup_rejection_is_not_success(self):
        call = CallHandler(CallConfig(record=False))
        call._session_uuid = "test-call"
        with patch("core.call_handler.esl_client.hangup", new=AsyncMock(return_value=False)):
            await call._initiate_hangup()
        await call._cleanup()
        self.assertEqual(call.state, CallState.FAILED)
        self.assertEqual(call.metrics.outcome, "technical_failure")

    async def test_esl_commands_require_positive_ack(self):
        client = ESLClient()
        for body, accepted in [("-ERR no such channel", False), ("", False), ("+OK", True)]:
            reply = ESLMessage()
            reply.body = body
            client._send_api = AsyncMock(return_value=reply)
            self.assertEqual(await client.hangup("test-call"), accepted)
            self.assertEqual(await client.transfer("test-call", "100"), accepted)


class CommandChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_late_reply_cannot_acknowledge_next_command(self):
        client = ESLClient()
        client._command_timeout_s = 0.02
        client._connected = client._authenticated = True
        client._send_command = AsyncMock()
        self.assertIsNone(await client._send_api("first"))
        late = ESLMessage()
        late.content_type = "api/response"
        late.body = "+OK"
        await client._reply_queue.put(late)
        self.assertIsNone(await client._send_api("second"))
        self.assertIsNone(await client._send_bgapi("third"))
        client._send_command.assert_awaited_once_with("api first")
        self.assertFalse(client.is_connected)

    async def test_cancelled_command_invalidates_channel(self):
        client = ESLClient()
        sent = asyncio.Event()
        async def send(command):
            sent.set()
        client._send_command = send
        task = asyncio.create_task(client._send_api("first"))
        await asyncio.wait_for(sent.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(client._command_channel_valid)
        self.assertIsNone(await client._send_api("second"))

    async def test_send_timeout_invalidates_channel(self):
        client = ESLClient()
        client._command_timeout_s = 0.02
        async def blocked(command):
            await asyncio.Event().wait()
        client._send_command = blocked
        self.assertIsNone(await asyncio.wait_for(client._send_api("first"), 1))
        self.assertFalse(client._command_channel_valid)

    async def test_wrong_reply_type_invalidates_channel(self):
        client = ESLClient()
        client._send_command = AsyncMock()
        reply = ESLMessage()
        reply.content_type = "command/reply"
        reply.body = "+OK"
        await client._reply_queue.put(reply)
        self.assertIsNone(await client._send_api("first"))
        self.assertFalse(client._command_channel_valid)

    async def test_bgapi_accepts_only_positive_reply(self):
        client = ESLClient()
        client._send_command = AsyncMock()
        for body, expected in [("-ERR", None), ("+OK job-test", "job-test")]:
            reply = ESLMessage()
            reply.content_type = "command/reply"
            reply.body = body
            await client._reply_queue.put(reply)
            self.assertEqual(await client._send_bgapi("test"), expected)
        self.assertTrue(client._command_channel_valid)


class AudioSendFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_disconnected_audio_send_is_not_silent(self):
        client = YandexRealtimeClient()
        with self.assertRaises(ConnectionError):
            await client.send_audio(b"ab")
        self.assertEqual(client.state.audio_chunks_sent, 0)

    async def test_failed_audio_send_is_not_counted(self):
        from unittest.mock import MagicMock
        client = YandexRealtimeClient()
        client._ws = MagicMock(closed=False)
        client._ws.send_bytes = AsyncMock(side_effect=OSError("test"))
        client.state.is_connected = True
        with self.assertRaises(ConnectionError):
            await client.send_audio(b"ab")
        self.assertFalse(client.is_connected)
        self.assertEqual(client.state.audio_chunks_sent, 0)

    async def test_audio_send_failure_finishes_conversation(self):
        call = CallHandler(CallConfig(record=False))
        call._realtime = AsyncMock()
        call._realtime.is_connected = True
        call._realtime.send_audio.side_effect = ConnectionError("test")
        call._session_uuid = "test-call"
        call._running = True
        call._state = CallState.ACTIVE
        with patch("core.call_handler.esl_client.hangup", new=AsyncMock(return_value=True)) as hangup:
            await call.feed_caller_audio(b"ab")
            hangup.assert_awaited_once_with("test-call")
        self.assertEqual(call.metrics.outcome, "technical_failure")
        self.assertFalse(call._running)

    async def test_audio_during_transfer_is_ignored(self):
        call = CallHandler(CallConfig(record=False))
        call._realtime = AsyncMock()
        call._running = True
        call._state = CallState.TRANSFERRING
        await call.feed_caller_audio(b"ab")
        call._realtime.send_audio.assert_not_awaited()


class ESLHandshakeAndCapacityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        secret = patch("core.esl_client.ESL_PASSWORD", "offline-test-secret")
        secret.start()
        self.addCleanup(secret.stop)

    def make_reply(self, content_type, ok=True):
        reply = ESLMessage()
        reply.content_type = content_type
        reply.headers["Reply-Text"] = "+OK" if ok else "-ERR"
        return reply

    def make_writer(self):
        from unittest.mock import MagicMock
        writer = MagicMock()
        writer.drain = AsyncMock()
        writer.wait_closed = AsyncMock()
        return writer

    async def test_auth_failure_closes_socket(self):
        client = ESLClient()
        writer = self.make_writer()
        replies = [self.make_reply("auth/request"), self.make_reply("command/reply", False)]
        with patch("core.esl_client.asyncio.open_connection", new=AsyncMock(return_value=(object(), writer))), patch("core.esl_client._read_esl_message", new=AsyncMock(side_effect=replies)):
            self.assertFalse(await client.connect())
        writer.close.assert_called_once()
        self.assertFalse(client.is_connected)
        self.assertFalse(client._command_channel_valid)
        self.assertIsNone(client._writer)

    async def test_subscription_failure_closes_socket(self):
        client = ESLClient()
        writer = self.make_writer()
        replies = [self.make_reply("auth/request"), self.make_reply("command/reply"), self.make_reply("command/reply", False)]
        with patch("core.esl_client.asyncio.open_connection", new=AsyncMock(return_value=(object(), writer))), patch("core.esl_client._read_esl_message", new=AsyncMock(side_effect=replies)):
            self.assertFalse(await client.connect())
        writer.close.assert_called_once()
        self.assertFalse(client.is_connected)
        self.assertIsNone(client._reader_task)

    async def test_handshake_timeout_closes_socket(self):
        client = ESLClient()
        client._connect_timeout_s = 0.02
        writer = self.make_writer()
        async def blocked(reader):
            await asyncio.Event().wait()
        with patch("core.esl_client.asyncio.open_connection", new=AsyncMock(return_value=(object(), writer))), patch("core.esl_client._read_esl_message", side_effect=blocked):
            self.assertFalse(await asyncio.wait_for(client.connect(), 1))
        writer.close.assert_called_once()
        self.assertFalse(client.is_connected)

    async def test_active_call_blocks_reconnection(self):
        client = ESLClient()
        client._active_calls["unresolved"] = {}
        with patch("core.esl_client.asyncio.open_connection", new=AsyncMock()) as open_socket:
            self.assertFalse(await client.connect())
            open_socket.assert_not_awaited()

    async def test_successful_handshake_reuses_connection(self):
        client = ESLClient()
        writer = self.make_writer()
        replies = iter([self.make_reply("auth/request"), self.make_reply("command/reply"), self.make_reply("command/reply")])
        async def read(reader):
            reply = next(replies, None)
            if reply is not None:
                return reply
            await asyncio.Event().wait()
        with patch("core.esl_client.asyncio.open_connection", new=AsyncMock(return_value=(object(), writer))) as open_socket, patch("core.esl_client._read_esl_message", side_effect=read):
            try:
                self.assertTrue(await client.connect())
                self.assertTrue(await client.connect())
                open_socket.assert_awaited_once()
                self.assertTrue(client.is_connected)
            finally:
                await client.disconnect()
        self.assertFalse(client.is_connected)
        self.assertIsNone(client._reader_task)

    async def test_event_overload_stops_reader(self):
        client = ESLClient()
        client._running = True
        client._max_event_tasks = 2
        event = self.make_reply("text/event-plain")
        async def blocked(msg):
            await asyncio.Event().wait()
        client._dispatch_event = blocked
        with patch("core.esl_client._read_esl_message", new=AsyncMock(side_effect=[event, event, event])):
            try:
                await asyncio.wait_for(client._reader_loop(), 1)
                self.assertEqual(len(client._event_tasks), 2)
                self.assertEqual(client._event_overflows, 1)
                self.assertFalse(client._command_channel_valid)
            finally:
                await client.disconnect()

    async def test_reply_queue_overload_stops_reader(self):
        client = ESLClient()
        client._running = True
        reply = self.make_reply("api/response")
        with patch("core.esl_client._read_esl_message", new=AsyncMock(side_effect=[reply, reply])):
            await asyncio.wait_for(client._reader_loop(), 1)
        self.assertEqual(client._reply_queue.qsize(), 1)
        self.assertFalse(client._command_channel_valid)

    async def test_reader_failure_does_not_retry(self):
        client = ESLClient()
        client._running = True
        with patch("core.esl_client._read_esl_message", new=AsyncMock(side_effect=OSError("test"))) as read:
            await asyncio.wait_for(client._reader_loop(), 1)
            read.assert_awaited_once()
        self.assertFalse(client._command_channel_valid)


class CallCorrelationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from core.call_correlation import CallCorrelation
        from uuid import uuid4
        self.registry = CallCorrelation()
        self.session = str(uuid4())
        self.other = str(uuid4())
        self.answer = AsyncMock()
        self.end = AsyncMock()
        await self.registry.reserve(self.session, self.answer, self.end)

    async def test_unrelated_events_are_ignored(self):
        self.assertFalse(await self.registry.answer(self.other))
        self.assertFalse(await self.registry.end(self.other, "NORMAL_CLEARING"))
        self.answer.assert_not_awaited()
        self.end.assert_not_awaited()

    async def test_duplicate_answers_start_once(self):
        results = await asyncio.gather(*[self.registry.answer(self.session) for _ in range(20)])
        self.assertEqual(sum(results), 1)
        self.answer.assert_awaited_once_with(self.session)

    async def test_duplicate_hangups_finish_once(self):
        results = await asyncio.gather(*[self.registry.end(self.session, "NORMAL_CLEARING") for _ in range(20)])
        self.assertEqual(sum(results), 1)
        self.end.assert_awaited_once_with("NORMAL_CLEARING")

    async def test_hangup_before_answer_blocks_start(self):
        self.assertTrue(await self.registry.end(self.session, "NO_ANSWER"))
        self.assertFalse(await self.registry.answer(self.session))
        self.answer.assert_not_awaited()

    async def test_slot_cannot_be_overwritten(self):
        with self.assertRaises(RuntimeError):
            await self.registry.reserve(self.other, AsyncMock(), AsyncMock())
        self.assertTrue(await self.registry.answer(self.session))

    async def test_release_requires_matching_ended_call(self):
        self.assertFalse(await self.registry.release(self.session))
        await self.registry.end(self.session, "NORMAL_CLEARING")
        self.assertFalse(await self.registry.release(self.other))
        self.assertTrue(await self.registry.release(self.session))
        await self.registry.reserve(self.other, AsyncMock(), AsyncMock())
        self.assertFalse(await self.registry.answer(self.session))

    async def test_invalid_uuid_rejected(self):
        from core.call_correlation import CallCorrelation
        with self.assertRaises(ValueError):
            await CallCorrelation().reserve("not-a-uuid", AsyncMock(), AsyncMock())


class LegacyMediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_pcm_arbitrary_read_boundaries(self):
        from core.legacy_media import PCMFrameBuffer
        original = bytes(range(256)) * 125
        buffer = PCMFrameBuffer(320)
        received = []
        offset = 0
        sizes = [1, 3, 79, 159, 319, 641, 17]
        i = 0
        while offset < len(original):
            size = sizes[i % len(sizes)]
            received.extend(buffer.feed(original[offset:offset + size]))
            offset += size
            i += 1
        self.assertEqual(len(received), 100)
        self.assertTrue(all(len(frame) == 320 for frame in received))
        self.assertEqual(b"".join(received), original)

    async def test_pcm_reset_drops_muted_tail(self):
        from core.legacy_media import PCMFrameBuffer
        buffer = PCMFrameBuffer(320)
        self.assertEqual(buffer.feed(b"a" * 159), [])
        buffer.reset()
        self.assertEqual(buffer.feed(b"b" * 320), [b"b" * 320])

    async def test_early_response_retained(self):
        from core.legacy_media import ResponseMailbox
        mailbox = ResponseMailbox()
        mailbox.publish("greeting")
        self.assertEqual(await mailbox.take(0.1), "greeting")
        with self.assertRaises(asyncio.TimeoutError):
            await mailbox.take(0.01)

    async def test_waiter_receives_later_response(self):
        from core.legacy_media import ResponseMailbox
        mailbox = ResponseMailbox()
        waiter = asyncio.create_task(mailbox.take(1))
        await asyncio.sleep(0)
        mailbox.publish("answer")
        self.assertEqual(await waiter, "answer")

    async def test_disconnect_wakes_waiter(self):
        from core.legacy_media import ResponseMailbox
        mailbox = ResponseMailbox()
        waiter = asyncio.create_task(mailbox.take(1))
        await asyncio.sleep(0)
        mailbox.fail("realtime_disconnected")
        with self.assertRaisesRegex(ConnectionError, "realtime_disconnected"):
            await waiter

    async def test_duplicate_unconsumed_response_fails_closed(self):
        from core.legacy_media import ResponseMailbox
        mailbox = ResponseMailbox()
        mailbox.publish("first")
        with self.assertRaises(RuntimeError):
            mailbox.publish("second")
        with self.assertRaises(ConnectionError):
            await mailbox.take(0.1)

    async def test_empty_response_is_distinct_from_missing_response(self):
        from core.legacy_media import ResponseMailbox
        mailbox = ResponseMailbox()
        mailbox.publish("")
        self.assertEqual(await mailbox.take(0.1), "")

    async def test_v8_source_compiles(self):
        from pathlib import Path
        path = Path(__file__).resolve().parents[1] / "fs_ai_agent_v8.py"
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


class StreamingTurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_audio_precedes_generation_completion(self):
        from core.streaming_contracts import TELEPHONY_PCM, SpokenDelta
        from core.streaming_turn import stream_turn
        first_audio = asyncio.Event()
        completed = asyncio.Event()
        class LLM:
            async def generate(self, transcript):
                yield SpokenDelta("Первый")
                await asyncio.wait_for(first_audio.wait(), 1)
                yield SpokenDelta(" ответ.")
                completed.set()
        class TTS:
            output_format = TELEPHONY_PCM
            async def synthesize(self, text):
                async for delta in text:
                    yield bytes((1, 0)) * 160
        writes = []
        class Sink:
            input_format = TELEPHONY_PCM
            flush = AsyncMock()
            async def write(self, pcm):
                if not writes:
                    assert not completed.is_set()
                    first_audio.set()
                writes.append(pcm)
        sink = Sink()
        await asyncio.wait_for(stream_turn(LLM(), TTS(), sink, "вопрос"), 2)
        self.assertEqual(len(writes), 2)
        self.assertEqual(b"".join(writes), bytes((1, 0)) * 320)
        self.assertTrue(completed.is_set())
        sink.flush.assert_not_awaited()

    async def test_split_samples_preserved(self):
        from core.streaming_contracts import TELEPHONY_PCM, SpokenDelta
        from core.streaming_turn import stream_turn
        class LLM:
            async def generate(self, transcript):
                yield SpokenDelta("да")
        class TTS:
            output_format = TELEPHONY_PCM
            async def synthesize(self, text):
                async for _ in text:
                    for part in (b"a", b"bc", b"def"):
                        yield part
        class Sink:
            input_format = TELEPHONY_PCM
            write = AsyncMock()
            flush = AsyncMock()
        sink = Sink()
        await stream_turn(LLM(), TTS(), sink, "x")
        self.assertEqual(b"".join(c.args[0] for c in sink.write.await_args_list), b"abcdef")

    async def test_truncated_sample_flushes(self):
        from core.streaming_contracts import TELEPHONY_PCM, SpokenDelta
        from core.streaming_turn import stream_turn
        class LLM:
            async def generate(self, transcript):
                yield SpokenDelta("да")
        class TTS:
            output_format = TELEPHONY_PCM
            async def synthesize(self, text):
                async for _ in text:
                    yield b"a"
        class Sink:
            input_format = TELEPHONY_PCM
            write = AsyncMock()
            flush = AsyncMock()
        sink = Sink()
        with self.assertRaisesRegex(ValueError, "truncated PCM"):
            await stream_turn(LLM(), TTS(), sink, "x")
        sink.flush.assert_awaited_once()
        sink.write.assert_not_awaited()

    async def test_cancellation_closes_providers_and_flushes(self):
        from core.streaming_contracts import TELEPHONY_PCM, SpokenDelta
        from core.streaming_turn import stream_turn
        generating_closed = asyncio.Event()
        synthesizing_closed = asyncio.Event()
        writing = asyncio.Event()
        class LLM:
            async def generate(self, transcript):
                try:
                    yield SpokenDelta("да")
                    await asyncio.Event().wait()
                finally:
                    generating_closed.set()
        class TTS:
            output_format = TELEPHONY_PCM
            async def synthesize(self, text):
                try:
                    async for _ in text:
                        yield b"ab"
                finally:
                    synthesizing_closed.set()
        class Sink:
            input_format = TELEPHONY_PCM
            flush = AsyncMock()
            async def write(self, pcm):
                writing.set()
                await asyncio.Event().wait()
        sink = Sink()
        task = asyncio.create_task(stream_turn(LLM(), TTS(), sink, "x"))
        await asyncio.wait_for(writing.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(generating_closed.is_set())
        self.assertTrue(synthesizing_closed.is_set())
        sink.flush.assert_awaited_once()

    async def test_format_mismatch_rejected(self):
        from core.streaming_contracts import PCMFormat, TELEPHONY_PCM
        from core.streaming_turn import stream_turn
        class TTS:
            output_format = PCMFormat(sample_rate=24000)
        class Sink:
            input_format = TELEPHONY_PCM
            write = AsyncMock()
        sink = Sink()
        with self.assertRaisesRegex(ValueError, "resampling"):
            await stream_turn(None, TTS(), sink, "x")
        sink.write.assert_not_awaited()


class OllamaStreamingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import web
        from core.ollama_streaming import OllamaStreamingLLM
        self.events = []
        self.requests = []
        self.status = 200
        self.release = None

        async def handler(request):
            self.requests.append(await request.json())
            if self.status != 200:
                return web.Response(status=self.status)
            response = web.StreamResponse(headers={"Content-Type": "application/x-ndjson"})
            await response.prepare(request)
            for i, event in enumerate(self.events):
                await response.write(json.dumps(event).encode("utf-8") + bytes((10,)))
                if i == 0 and self.release is not None:
                    await asyncio.wait_for(self.release.wait(), 2)
            await response.write_eof()
            return response

        app = web.Application()
        app.router.add_post("/api/chat", handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        self.addAsyncCleanup(self.runner.cleanup)
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.llm = OllamaStreamingLLM("test-model", "test prompt",
                                     base_url=f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}")

    async def test_real_http_delivers_before_stream_end(self):
        from contextlib import aclosing
        self.release = asyncio.Event()
        self.events = [
            {"message": {"content": "first", "thinking": "never speak"}, "done": False},
            {"message": {"content": " second"}, "done": True},
        ]
        async with aclosing(self.llm.generate("question")) as stream:
            try:
                first = await asyncio.wait_for(anext(stream), 1)
                self.assertEqual(first.text, "first")
            finally:
                self.release.set()
            self.assertEqual([x.text async for x in stream], [" second"])
        self.assertTrue(self.requests[0]["stream"])
        self.assertFalse(self.requests[0]["think"])
        self.assertEqual(self.requests[0]["options"]["num_predict"], 160)

    async def test_truncated_stream_rejected(self):
        self.events = [{"message": {"content": "partial"}, "done": False}]
        with self.assertRaisesRegex(ConnectionError, "incomplete_stream"):
            _ = [x async for x in self.llm.generate("question")]

    async def test_provider_error_rejected(self):
        self.events = [{"error": "test failure"}]
        with self.assertRaisesRegex(ConnectionError, "provider_error"):
            _ = [x async for x in self.llm.generate("question")]

    async def test_unexpected_tool_call_rejected(self):
        self.events = [{"message": {"tool_calls": [{"function": {"name": "unknown"}}]}, "done": True}]
        with self.assertRaisesRegex(ValueError, "unexpected tool"):
            _ = [x async for x in self.llm.generate("question")]

    async def test_http_failure_rejected(self):
        self.status = 503
        with self.assertRaisesRegex(ConnectionError, "http_503"):
            _ = [x async for x in self.llm.generate("question")]

    async def test_non_loopback_endpoint_rejected(self):
        from core.ollama_streaming import OllamaStreamingLLM
        with self.assertRaises(ValueError):
            OllamaStreamingLLM("model", "prompt", base_url="http://example.com:11434")


    async def test_observed_tokens_and_missing_provider_counts(self):
        from core.voice_usage import UsageLedger
        ledger = UsageLedger()
        self.llm.usage = ledger
        self.events = [
            {"message": {"content": "first"}, "done": False},
            {"message": {"content": " second"}, "done": True,
             "prompt_eval_count": 35, "eval_count": 4},
        ]
        self.assertEqual("".join([x.text async for x in self.llm.generate("question")]), "first second")
        self.events = [{"message": {"content": "another"}, "done": True}]
        _ = [x async for x in self.llm.generate("question")]
        first, second = ledger.snapshot()["operations"]
        self.assertEqual(first["observed"]["input_tokens"], 35)
        self.assertEqual(first["observed"]["output_tokens"], 4)
        self.assertEqual(first["observed"]["output_characters"], 12)
        self.assertTrue(first["transport_complete"])
        self.assertTrue(second["transport_complete"])
        self.assertNotIn("input_tokens", second["observed"])

    async def test_interrupted_stream_usage_remains_unconfirmed(self):
        from core.voice_usage import UsageLedger
        ledger = UsageLedger()
        self.llm.usage = ledger
        self.events = [{"message": {"content": "partial"}, "done": False}]
        with self.assertRaises(ConnectionError):
            _ = [x async for x in self.llm.generate("question")]
        snapshot = ledger.snapshot()
        self.assertEqual(snapshot["unconfirmed_operations"], 1)
        self.assertEqual(snapshot["operations"][0]["observed"], {"output_characters": 7})


class ToneStreamingTests(unittest.IsolatedAsyncioTestCase):
    def make_pipeline(self):
        from types import SimpleNamespace
        import threading
        class Pipeline:
            CHUNK_SIZE = 2400
            def __init__(self):
                self.calls = []
                self.threads = []
                self.finalized = None
            def forward(self, samples, state):
                self.threads.append(threading.get_ident())
                self.calls.append((samples.copy(), state))
                n = len(self.calls)
                return ([SimpleNamespace(text="phrase")] if n == 2 else [], n)
            def finalize(self, state):
                self.finalized = state
                return [SimpleNamespace(text="last")], state
        return Pipeline()

    async def test_pcm_state_padding_and_worker_thread(self):
        import numpy as np
        import threading
        from core.tone_streaming import ToneStreamingSTT
        pipeline = self.make_pipeline()
        source = np.arange(-2401, 2401, dtype="<i2")
        raw = source.tobytes()
        async def audio():
            for offset in range(0, len(raw), 319):
                yield raw[offset:offset+319]
        result = [x async for x in ToneStreamingSTT(pipeline).recognize(audio())]
        self.assertEqual([x.text for x in result], ["phrase", "last"])
        self.assertTrue(all(x.final for x in result))
        self.assertEqual(len(pipeline.calls), 4)
        self.assertEqual([state for _, state in pipeline.calls], [None, 1, 2, 3])
        self.assertEqual(pipeline.finalized, 4)
        self.assertTrue(np.all(pipeline.calls[0][0] == 0))
        data = np.concatenate([x for x, _ in pipeline.calls[1:]])
        self.assertEqual(data.dtype, np.dtype("int32"))
        np.testing.assert_array_equal(data[:len(source)], source)
        self.assertTrue(np.all(data[len(source):] == 0))
        self.assertNotIn(threading.get_ident(), pipeline.threads)

    async def test_phrase_delivered_before_audio_stream_ends(self):
        from core.tone_streaming import ToneStreamingSTT
        received = asyncio.Event()
        async def audio():
            yield bytes(4800)
            await asyncio.wait_for(received.wait(), 1)
        stream = ToneStreamingSTT(self.make_pipeline()).recognize(audio())
        try:
            self.assertEqual((await asyncio.wait_for(anext(stream), 1)).text, "phrase")
            received.set()
            self.assertEqual([x.text async for x in stream], ["last"])
        finally:
            await stream.aclose()

    async def test_truncated_sample_is_rejected(self):
        from core.tone_streaming import ToneStreamingSTT
        async def audio():
            yield bytes(1)
        with self.assertRaisesRegex(ValueError, "truncated PCM"):
            _ = [x async for x in ToneStreamingSTT(self.make_pipeline()).recognize(audio())]

    async def test_overlapping_sessions_are_rejected(self):
        from core.tone_streaming import ToneStreamingSTT
        adapter = ToneStreamingSTT(self.make_pipeline())
        async def audio():
            yield bytes(4800)
        first = adapter.recognize(audio())
        try:
            await anext(first)
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                _ = [x async for x in adapter.recognize(audio())]
        finally:
            await first.aclose()

    async def test_timeout_quarantines_native_pipeline(self):
        import threading
        from core.tone_streaming import ToneStreamingSTT
        pipeline = self.make_pipeline()
        release = threading.Event()
        finished = threading.Event()
        def blocked(samples, state):
            try:
                release.wait(2)
                return [], None
            finally:
                finished.set()
        pipeline.forward = blocked
        adapter = ToneStreamingSTT(pipeline, inference_timeout_s=0.05)
        async def audio():
            yield bytes(4800)
        try:
            with self.assertRaises(asyncio.TimeoutError):
                _ = [x async for x in adapter.recognize(audio())]
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                _ = [x async for x in adapter.recognize(audio())]
        finally:
            release.set()
            self.assertTrue(await asyncio.to_thread(finished.wait, 1))

    async def test_empty_input_is_finalized(self):
        from core.tone_streaming import ToneStreamingSTT
        pipeline = self.make_pipeline()
        async def audio():
            if False:
                yield b""
        result = [x async for x in ToneStreamingSTT(pipeline).recognize(audio())]
        self.assertEqual([x.text for x in result], ["last"])
        self.assertEqual(pipeline.finalized, 1)


    async def test_usage_distinguishes_input_and_padded_inference(self):
        from core.tone_streaming import ToneStreamingSTT
        from core.voice_usage import UsageLedger
        ledger = UsageLedger()
        async def audio():
            yield bytes(4800)
            yield bytes(2)
        _ = [x async for x in ToneStreamingSTT(self.make_pipeline(), usage=ledger).recognize(audio())]
        event = ledger.snapshot()["operations"][0]
        self.assertTrue(event["transport_complete"])
        self.assertEqual(event["observed"]["input_pcm_bytes"], 4802)
        self.assertEqual(event["observed"]["successful_inference_chunks"], 4)
        self.assertEqual(event["observed"]["sample_rate_hz"], 8000)


class PCMResamplerTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_chunk_independence_and_duration(self):
        import numpy as np
        from core.pcm_resampler import PCM24To8
        rng = np.random.default_rng(42)
        raw = rng.integers(-30000, 30000, 24000, dtype=np.int16).astype("<i2").tobytes()
        whole = PCM24To8()
        expected = whole.feed(raw) + whole.finish()
        split = PCM24To8()
        actual = b"".join(split.feed(raw[i:i+317]) for i in range(0, len(raw), 317))
        actual += split.finish()
        self.assertEqual(len(actual), 16000)
        self.assertEqual(actual, expected)

    async def test_filter_passband_and_alias_rejection(self):
        import numpy as np
        from core.pcm_resampler import PCM24To8
        def rms(freq):
            t = np.arange(24000) / 24000
            raw = (12000 * np.sin(2*np.pi*freq*t)).astype("<i2").tobytes()
            result = np.frombuffer(PCM24To8().feed(raw), dtype="<i2")[100:].astype(float)
            return np.sqrt(np.mean(result**2))
        self.assertGreater(rms(1000), 8000)
        self.assertLess(rms(6000), rms(1000) * 0.01)

    async def test_partial_sample_and_finish_validation(self):
        from core.pcm_resampler import PCM24To8
        converter = PCM24To8()
        self.assertEqual(converter.feed(b"a"), b"")
        with self.assertRaisesRegex(ValueError, "truncated PCM"):
            converter.finish()
        with self.assertRaises(RuntimeError):
            converter.feed(b"bc")

    async def test_dc_and_output_range(self):
        import numpy as np
        from core.pcm_resampler import PCM24To8
        raw = np.full(2400, 32767, dtype="<i2").tobytes()
        result = np.frombuffer(PCM24To8().feed(raw), dtype="<i2")
        self.assertEqual(len(result), 800)
        self.assertTrue(np.all(result[100:] == 32767))
        self.assertGreaterEqual(result.min(), -32768)

    async def test_wrapper_delivers_before_provider_finishes(self):
        from contextlib import aclosing
        from core.pcm_resampler import TelephoneTTS
        from core.streaming_contracts import PCMFormat, TELEPHONY_PCM
        release = asyncio.Event()
        class Native:
            output_format = PCMFormat(sample_rate=24000)
            async def synthesize(self, text):
                yield bytes(960)
                await asyncio.wait_for(release.wait(), 1)
                yield bytes(960)
        async def text():
            yield "test"
        adapter = TelephoneTTS(Native())
        self.assertEqual(adapter.output_format, TELEPHONY_PCM)
        async with aclosing(adapter.synthesize(text())) as audio:
            self.assertEqual(len(await asyncio.wait_for(anext(audio), 1)), 320)
            release.set()
            self.assertEqual(len(b"".join([x async for x in audio])), 320)

    async def test_wrong_native_rate_rejected(self):
        from core.pcm_resampler import TelephoneTTS
        from core.streaming_contracts import TELEPHONY_PCM
        class Native:
            output_format = TELEPHONY_PCM
        with self.assertRaises(ValueError):
            TelephoneTTS(Native())


class QwenOmniStreamingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import web
        from core.qwen_omni_tts import QwenOmniStreamingTTS
        self.requests = []
        self.chunks = [b"a", b"bc", b"def"]
        self.content_type = "audio/pcm"
        self.status = 200
        self.release = None

        async def handler(request):
            self.requests.append(await request.json())
            if self.status != 200:
                return web.Response(status=self.status)
            response = web.StreamResponse(headers={"Content-Type": self.content_type})
            await response.prepare(request)
            for i, chunk in enumerate(self.chunks):
                await response.write(chunk)
                if i == 0 and self.release is not None:
                    await asyncio.wait_for(self.release.wait(), 2)
            await response.write_eof()
            return response

        app = web.Application()
        app.router.add_post("/v1/audio/speech", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.tts = QwenOmniStreamingTTS("test-model", "test-voice",
                                       base_url=f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}")

    async def text(self):
        yield "Здравствуйте."

    async def test_streaming_http_and_sample_integrity(self):
        from contextlib import aclosing
        self.chunks = [b"ab", b"c", b"def"]
        self.release = asyncio.Event()
        async with aclosing(self.tts.synthesize(self.text())) as stream:
            try:
                self.assertEqual(await asyncio.wait_for(anext(stream), 1), b"ab")
            finally:
                self.release.set()
            self.assertEqual(b"".join([x async for x in stream]), b"cdef")
        self.assertTrue(self.requests[0]["stream"])
        self.assertEqual(self.requests[0]["response_format"], "pcm")

    async def test_phrase_boundary_before_llm_finishes(self):
        from core.qwen_omni_tts import phrases
        release = asyncio.Event()
        async def text():
            yield "Добрый день. "
            await asyncio.wait_for(release.wait(), 1)
            yield "Следующий вопрос."
        stream = phrases(text())
        try:
            self.assertEqual(await asyncio.wait_for(anext(stream), 1), "Добрый день.")
            release.set()
            self.assertEqual([x async for x in stream], ["Следующий вопрос."])
        finally:
            await stream.aclose()

    async def test_odd_pcm_and_empty_output_rejected(self):
        for chunks in ([b"a"], []):
            self.chunks = chunks
            with self.assertRaisesRegex(ValueError, "invalid or empty"):
                _ = [x async for x in self.tts.synthesize(self.text())]

    async def test_http_error_rejected(self):
        self.status = 503
        with self.assertRaisesRegex(ConnectionError, "tts_http_503"):
            _ = [x async for x in self.tts.synthesize(self.text())]

    async def test_non_pcm_rejected(self):
        self.content_type = "audio/wav"
        with self.assertRaisesRegex(ValueError, "unexpected TTS response"):
            _ = [x async for x in self.tts.synthesize(self.text())]


    async def test_usage_per_phrase_before_resampling(self):
        from core.voice_usage import UsageLedger
        ledger = UsageLedger()
        self.tts.usage = ledger
        async def text():
            yield "Первый. Второй."
        data = b"".join([x async for x in self.tts.synthesize(text())])
        events = ledger.snapshot()["operations"]
        self.assertEqual(len(data), 12)
        self.assertEqual(len(events), 2)
        for event in events:
            self.assertTrue(event["transport_complete"])
            self.assertEqual(event["observed"]["submitted_characters"], 7)
            self.assertEqual(event["observed"]["received_audio_samples"], 3)
            self.assertEqual(event["observed"]["sample_rate_hz"], 24000)

    async def test_invalid_audio_leaves_usage_unconfirmed(self):
        from core.voice_usage import UsageLedger
        ledger = UsageLedger()
        self.tts.usage = ledger
        self.chunks = [b"a"]
        with self.assertRaises(ValueError):
            _ = [x async for x in self.tts.synthesize(self.text())]
        event = ledger.snapshot()["operations"][0]
        self.assertFalse(event["transport_complete"])
        self.assertEqual(event["observed"]["received_pcm_bytes"], 1)
        self.assertNotIn("received_audio_samples", event["observed"])


class VoiceBenchmarkTests(unittest.IsolatedAsyncioTestCase):
    def providers(self):
        from core.streaming_contracts import TELEPHONY_PCM, PCMFormat, Recognition, SpokenDelta
        from core.pcm_resampler import TelephoneTTS
        class STT:
            input_format = TELEPHONY_PCM
            async def recognize(self, audio):
                async for _ in audio:
                    pass
                yield Recognition("test private transcript", True)
        class LLM:
            async def generate(self, transcript):
                if transcript != "test private transcript":
                    raise AssertionError("incorrect transcript")
                yield SpokenDelta("first")
                yield SpokenDelta(" second")
        class NativeTTS:
            output_format = PCMFormat(sample_rate=24000)
            async def synthesize(self, text):
                async for _ in text:
                    yield bytes(960)
        return STT(), LLM(), TelephoneTTS(NativeTTS())

    async def audio(self):
        for _ in range(10):
            yield bytes(320)

    async def test_complete_pipeline_measures_and_counts(self):
        from core.voice_benchmark import benchmark_turn
        result = await benchmark_turn(*self.providers(), self.audio())
        self.assertAlmostEqual(result["input_audio_s"], 0.2)
        self.assertAlmostEqual(result["output_audio_s"], 0.04)
        self.assertEqual(result["final_phrases"], 1)
        self.assertEqual(result["output_mode"], "count_only_not_audible")
        for key in ("first_final_phrase_ms", "stt_tail_ms", "llm_first_text_ms",
                    "tts_first_pcm_from_first_text_ms", "end_input_to_first_sink_ms", "total_ms"):
            self.assertGreaterEqual(result[key], 0)
        self.assertNotIn("test private transcript", json.dumps(result))

    async def test_partial_recognition_never_triggers_llm(self):
        from core.voice_benchmark import benchmark_turn
        from core.streaming_contracts import TELEPHONY_PCM, Recognition
        class STT:
            input_format = TELEPHONY_PCM
            async def recognize(self, audio):
                async for _ in audio:
                    yield Recognition("partial", False)
        _, llm, tts = self.providers()
        with self.assertRaisesRegex(ValueError, "no recognized speech"):
            await benchmark_turn(STT(), llm, tts, self.audio())

    async def test_input_duration_limit(self):
        from core.voice_benchmark import benchmark_turn
        with self.assertRaisesRegex(ValueError, "input duration limit"):
            await benchmark_turn(*self.providers(), self.audio(), max_audio_s=0.1)

    async def test_timeout_cancels_stalled_input(self):
        from core.voice_benchmark import benchmark_turn
        closed = asyncio.Event()
        async def stalled():
            try:
                yield bytes(320)
                await asyncio.Event().wait()
            finally:
                closed.set()
        with self.assertRaises(asyncio.TimeoutError):
            await benchmark_turn(*self.providers(), stalled(), timeout_s=0.05)
        self.assertTrue(closed.is_set())

    async def test_wav_reader_checks_rate_and_chunks(self):
        import wave
        from pathlib import Path
        from scripts.benchmark_local_voice import wav_audio
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.wav"
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(8000)
                w.writeframes(bytes(640))
            self.assertEqual([len(x) async for x in wav_audio(path, paced=False)], [320, 320])
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(bytes(640))
            with self.assertRaisesRegex(ValueError, "8 kHz"):
                _ = [x async for x in wav_audio(path, paced=False)]


class LocalVoicePreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_gpu_inventory_parses_memory(self):
        from scripts.local_voice_preflight import gpu_report
        from types import SimpleNamespace
        output = "0, NVIDIA GeForce RTX 3090, 24576, 8192, 16384, 590.00" + chr(10)
        with patch("scripts.local_voice_preflight.shutil.which", return_value="/usr/bin/nvidia-smi"), patch(
            "scripts.local_voice_preflight.subprocess.run", return_value=SimpleNamespace(stdout=output)
        ):
            report = gpu_report()
        self.assertTrue(report["available"])
        self.assertEqual(report["devices"][0]["free_mib"], 16384)

    async def test_missing_gpu_does_not_raise(self):
        from scripts.local_voice_preflight import gpu_report
        with patch("scripts.local_voice_preflight.shutil.which", return_value=None):
            self.assertFalse(gpu_report()["available"])

    async def test_artifacts_require_nonempty_files(self):
        from scripts.local_voice_preflight import artifacts
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "model.onnx").write_bytes(b"test")
            (Path(tmp) / "kenlm.bin").touch()
            report = artifacts(tmp)
            self.assertTrue(report["model.onnx"]["present"])
            self.assertFalse(report["kenlm.bin"]["present"])

    async def test_loopback_inventory_matches_exact_model(self):
        from scripts.local_voice_preflight import model_inventory
        import aiohttp
        from aiohttp import web
        async def handler(request):
            return web.json_response({"models": [{"name": "qwen:test"}]})
        app = web.Application()
        app.router.add_get("/api/tags", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        async with aiohttp.ClientSession(trust_env=False) as session:
            report = await model_inventory(session, port, "/api/tags", "models", "name", "qwen:test")
            absent = await model_inventory(session, port, "/api/tags", "models", "name", "qwen:other")
        self.assertTrue(report["expected_model_present"])
        self.assertFalse(absent["expected_model_present"])

    async def test_provider_http_error_is_not_ready(self):
        from scripts.local_voice_preflight import model_inventory
        import aiohttp
        from aiohttp import web
        async def handler(request):
            return web.Response(status=503)
        app = web.Application()
        app.router.add_get("/v1/models", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        async with aiohttp.ClientSession(trust_env=False) as session:
            report = await model_inventory(session, port, "/v1/models", "data", "id", "test")
        self.assertFalse(report["reachable"])
        self.assertEqual(report["reason"], "http_503")


class ProviderSelectorTests(unittest.TestCase):
    def setUp(self):
        from core.provider_selector import ProviderSelector, VoiceProfile
        self.primary = VoiceProfile("local", "rev1", True)
        self.backup = VoiceProfile("yandex", "rev2", True)
        self.selector = ProviderSelector([self.primary, self.backup], clock=lambda: 100.0)

    def ready(self, profile, **changes):
        from core.provider_selector import Readiness
        values = dict(profile_id=profile.profile_id, revision=profile.revision, checked_at=95.0,
                      stt_ready=True, llm_ready=True, tts_ready=True, media_ready=True, budget_ready=True)
        values.update(changes)
        return Readiness(**values)

    def test_primary_selected_in_configured_order(self):
        result = self.selector.reserve("call1", [self.ready(self.backup), self.ready(self.primary)])
        self.assertEqual(result, self.primary)

    def test_budget_failure_selects_backup_before_call(self):
        result = self.selector.reserve("call1", [self.ready(self.primary, budget_ready=False), self.ready(self.backup)])
        self.assertEqual(result, self.backup)

    def test_stale_future_conflicting_or_wrong_revision_rejected(self):
        from core.provider_selector import NoReadyProfile
        for changes in ({"checked_at": 1.0}, {"checked_at": 101.0},
                        {"checked_at": float("nan")}, {"revision": "old"}, {"media_ready": False}):
            with self.assertRaises(NoReadyProfile):
                self.selector.reserve("call1", [self.ready(self.primary, **changes)])
        with self.assertRaises(NoReadyProfile):
            self.selector.reserve("call1", [self.ready(self.primary), self.ready(self.primary)])

    def test_unapproved_profile_never_selected(self):
        from core.provider_selector import VoiceProfile, ProviderSelector, NoReadyProfile
        profile = VoiceProfile("unapproved", "rev1")
        with self.assertRaises(NoReadyProfile):
            ProviderSelector([profile], clock=lambda: 100.0).reserve("call1", [self.ready(profile)])

    def test_failure_retains_slot_until_terminal_confirmation(self):
        self.selector.reserve("call1", [self.ready(self.primary)])
        self.selector.mark_failure("call1")
        with self.assertRaises(RuntimeError):
            self.selector.release("call1", terminal_confirmed=False)
        with self.assertRaises(RuntimeError):
            self.selector.reserve("call2", [self.ready(self.backup)])
        self.selector.release("call1", terminal_confirmed=True)
        self.assertEqual(self.selector.reserve("call2", [self.ready(self.primary), self.ready(self.backup)]), self.backup)

    def test_operator_recovery_requires_no_active_call_and_fresh_readiness(self):
        from core.provider_selector import NoReadyProfile
        self.selector.reserve("call1", [self.ready(self.primary)])
        self.selector.mark_failure("call1")
        with self.assertRaises(RuntimeError):
            self.selector.clear_quarantine("local", operator_confirmed=True)
        self.selector.release("call1", terminal_confirmed=True)
        with self.assertRaises(RuntimeError):
            self.selector.clear_quarantine("local", operator_confirmed=False)
        self.selector.clear_quarantine("local", operator_confirmed=True)
        with self.assertRaises(NoReadyProfile):
            self.selector.reserve("call2", [self.ready(self.primary, checked_at=1.0)])
        self.assertEqual(self.selector.reserve("call2", [self.ready(self.primary)]), self.primary)

    def test_unrelated_session_cannot_release_or_quarantine(self):
        self.selector.reserve("call1", [self.ready(self.primary)])
        with self.assertRaises(RuntimeError):
            self.selector.release("call2", terminal_confirmed=True)
        with self.assertRaises(RuntimeError):
            self.selector.mark_failure("call2")


class DurableProviderSelectorTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from core.provider_state_store import ProviderStateStore
        from core.provider_selector import VoiceProfile, Readiness
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "voice-state.db"
        self.store = ProviderStateStore(self.path)
        self.store.initialize()
        self.profiles = [VoiceProfile("local", "rev1", True), VoiceProfile("yandex", "rev2", True)]
        self.readiness = [Readiness(p.profile_id, p.revision, 95.0, True, True, True, True, True)
                          for p in self.profiles]

    def selector(self, profiles=None):
        from core.provider_selector import ProviderSelector
        from core.provider_state_store import ProviderStateStore
        return ProviderSelector(profiles or self.profiles, clock=lambda: 100.0,
                                store=ProviderStateStore(self.path))

    def test_restart_retains_unresolved_reservation(self):
        self.selector().reserve("session1", self.readiness)
        with self.assertRaisesRegex(RuntimeError, "not reconciled"):
            self.selector().reserve("session2", self.readiness)
        self.selector().release("session1", terminal_confirmed=True)
        self.assertEqual(self.selector().reserve("session2", self.readiness).profile_id, "local")

    def test_restart_retains_quarantine(self):
        first = self.selector()
        first.reserve("session1", self.readiness)
        first.mark_failure("session1")
        first.release("session1", terminal_confirmed=True)
        second = self.selector()
        self.assertEqual(second.reserve("session2", self.readiness).profile_id, "yandex")
        second.release("session2", terminal_confirmed=True)
        second.clear_quarantine("local", operator_confirmed=True)
        self.assertEqual(self.selector().reserve("session3", self.readiness).profile_id, "local")

    def test_reinitialization_never_resets_reservation(self):
        self.selector().reserve("session1", self.readiness)
        self.store.initialize()
        with self.assertRaisesRegex(RuntimeError, "not reconciled"):
            self.selector().reserve("session2", self.readiness)

    def test_changed_profile_list_does_not_forget_old_session(self):
        self.selector().reserve("session1", self.readiness)
        changed = self.selector(self.profiles[1:])
        with self.assertRaisesRegex(RuntimeError, "not reconciled"):
            changed.reserve("session2", self.readiness)
        changed.release("session1", terminal_confirmed=True)
        self.assertEqual(changed.reserve("session2", self.readiness).profile_id, "yandex")

    def test_concurrent_selectors_only_one_wins(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier = Barrier(8)
        def attempt(i):
            selector = self.selector()
            barrier.wait(timeout=3)
            try:
                selector.reserve(f"session{i}", self.readiness)
                return i
            except RuntimeError as exc:
                if "not reconciled" not in str(exc):
                    raise
                return None
        with ThreadPoolExecutor(max_workers=8) as executor:
            winners = [i for i in executor.map(attempt, range(8)) if i is not None]
        self.assertEqual(len(winners), 1)
        with self.store.transaction() as state:
            self.assertEqual(state.active[0], f"session{winners[0]}")

    def test_missing_database_does_not_create_new_state(self):
        import sqlite3
        self.path.unlink()
        with self.assertRaises(sqlite3.OperationalError):
            self.selector().reserve("session1", self.readiness)
        self.assertFalse(self.path.exists())

    def test_missing_parent_does_not_create_new_state(self):
        import sqlite3
        from core.provider_state_store import ProviderStateStore
        path = self.path.parent / "missing" / "voice-state.db"
        store = ProviderStateStore(path)
        with self.assertRaises(sqlite3.OperationalError):
            with store.transaction():
                self.fail("missing state must not be opened")
        self.assertFalse(path.parent.exists())

    def test_rollback_does_not_release_session(self):
        self.selector().reserve("session1", self.readiness)
        with self.assertRaises(ValueError):
            with self.store.transaction() as state:
                state.active = None
                raise ValueError("forced rollback")
        with self.assertRaisesRegex(RuntimeError, "not reconciled"):
            self.selector().reserve("session2", self.readiness)


class VoiceCostTests(unittest.TestCase):
    def test_exact_cost_and_billing_blocks(self):
        from core.voice_cost import Rate, Usage, Tariff
        tariff = Tariff("test-v1", {
            "stt": Rate("ms", 15000, "0.20", True),
            "llm": Rate("token", 1000, "0.50", False),
            "local": Rate("ms", 60000, "0", False),
        })
        result = tariff.estimate([Usage("stt", "ms", 15001), Usage("llm", "token", 500),
                                  Usage("local", "ms", 100)])
        self.assertEqual(result["total_microrub"], 650000)
        self.assertEqual(result["tariff_revision"], "test-v1")
        self.assertEqual(result["cost_microrub"]["local"], 0)

    def test_missing_is_not_zero(self):
        from core.voice_cost import Rate, Usage, Tariff
        tariff = Tariff("test-v1", {"stt": Rate("ms", 1000, "0.10", False),
                                  "tts": Rate("char", 1000, "1", True)})
        result = tariff.estimate([Usage("stt", "ms", 1000)])
        self.assertIsNone(result["total_microrub"])
        self.assertEqual(result["known_microrub"], 100000)
        self.assertEqual(result["missing_meters"], ["tts"])
        result = tariff.estimate([Usage("stt", "ms", 1000), Usage("tts", "char", None)])
        self.assertIsNone(result["total_microrub"])

    def test_duplicate_unknown_and_wrong_unit_rejected(self):
        from core.voice_cost import Rate, Usage, Tariff
        tariff = Tariff("test-v1", {"stt": Rate("ms", 1000, "0.10", False)})
        for records in ([Usage("stt", "s", 1)], [Usage("unknown", "ms", 1)],
                        [Usage("stt", "ms", 1), Usage("stt", "ms", 2)]):
            with self.assertRaises(ValueError):
                tariff.estimate(records)

    def test_no_negative_float_or_boolean_usage(self):
        from core.voice_cost import Rate
        rate = Rate("ms", 1000, "0.10", False)
        for count in (-1, 0.1, True):
            with self.assertRaises(ValueError):
                rate.estimate_microrub(count)

    def test_fractional_microrub_rounded_conservatively(self):
        from core.voice_cost import Rate
        self.assertEqual(Rate("token", 1000, "0.000001", False).estimate_microrub(1), 1)


class VoiceBudgetTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from core.voice_budget import VoiceBudget
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "budget.db"
        self.budget = VoiceBudget(self.path)
        self.budget.initialize()
        self.budget.configure_period("test", 10000000)

    def test_limit_and_restart(self):
        from core.voice_budget import VoiceBudget, BudgetExceeded
        self.budget.reserve("call1", "test", "v1", 7000000)
        reopened = VoiceBudget(self.path)
        with self.assertRaises(BudgetExceeded):
            reopened.reserve("call2", "test", "v1", 4000000)
        self.assertEqual(reopened.summary("test")["available_micro"], 3000000)

    def test_settlement_is_idempotent_and_releases_unused_reserve(self):
        self.budget.reserve("call1", "test", "v1", 7000000)
        self.budget.settle("call1", "v1", 2000000)
        self.budget.settle("call1", "v1", 2000000)
        self.assertEqual(self.budget.summary("test")["settled_micro"], 2000000)
        self.assertEqual(self.budget.summary("test")["available_micro"], 8000000)
        with self.assertRaises(ValueError):
            self.budget.settle("call1", "v1", 3000000)

    def test_unknown_cost_or_wrong_tariff_retains_reserve(self):
        self.budget.reserve("call1", "test", "v1", 7000000)
        with self.assertRaises(ValueError):
            self.budget.settle("call1", "v1", None)
        with self.assertRaises(ValueError):
            self.budget.settle("call1", "v2", 0)
        self.assertEqual(self.budget.summary("test")["reserved_micro"], 7000000)

    def test_overrun_is_recorded_and_blocks_new_calls(self):
        from core.voice_budget import BudgetExceeded
        self.budget.reserve("call1", "test", "v1", 7000000)
        self.budget.settle("call1", "v1", 12000000)
        self.assertEqual(self.budget.summary("test")["available_micro"], -2000000)
        with self.assertRaises(BudgetExceeded):
            self.budget.reserve("call2", "test", "v1", 1)

    def test_duplicate_session_cannot_reserve_twice(self):
        import sqlite3
        self.budget.reserve("call1", "test", "v1", 1000000)
        with self.assertRaises(sqlite3.IntegrityError):
            self.budget.reserve("call1", "test", "v1", 1000000)
        self.assertEqual(self.budget.summary("test")["reserved_micro"], 1000000)

    def test_concurrent_budget_reservation(self):
        from concurrent.futures import ThreadPoolExecutor
        from core.voice_budget import VoiceBudget, BudgetExceeded
        def attempt(i):
            try:
                VoiceBudget(self.path).reserve(str(i), "test", "v1", 3000000)
                return True
            except BudgetExceeded:
                return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(8))), 3)
        self.assertEqual(self.budget.summary("test")["reserved_micro"], 9000000)

    def test_unknown_period_fails_closed(self):
        from core.voice_budget import BudgetExceeded
        with self.assertRaises(BudgetExceeded):
            self.budget.reserve("call1", "unknown", "v1", 100)


class UsageLedgerTests(unittest.TestCase):
    def test_limit_and_snapshot_isolation(self):
        from core.voice_usage import UsageLedger
        ledger = UsageLedger(max_operations=1)
        event = ledger.begin("ollama_llm")
        event.add("output_characters", 3)
        snapshot = ledger.snapshot()
        snapshot["operations"][0]["observed"]["output_characters"] = 100
        self.assertEqual(ledger.snapshot()["operations"][0]["observed"]["output_characters"], 3)
        with self.assertRaises(RuntimeError):
            ledger.begin("qwen_tts")
        event.finish()
        with self.assertRaises(RuntimeError):
            event.add("output_characters", 1)
        self.assertEqual(ledger.snapshot()["unconfirmed_operations"], 0)

    def test_reject_invalid_counters(self):
        from core.voice_usage import UsageLedger
        event = UsageLedger().begin("tone_stt")
        for value in (True, -1, 0.5):
            with self.assertRaises(ValueError):
                event.add("input_pcm_bytes", value)


class LegacyESLTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from core.legacy_esl import LegacyESLClient
        self.commands = []
        self.event_writer = None
        self.event_ready = asyncio.Event()
        self.command_ready = asyncio.Event()
        self.release = asyncio.Event()
        self.writers = set()
        self.tasks = set()

        async def handler(reader, writer):
            task = asyncio.current_task()
            self.tasks.add(task)
            self.writers.add(writer)
            async def send(data):
                writer.write(data)
                await writer.drain()
            try:
                await send(b"Content-Type: auth/request\n\n")
                auth = await reader.readuntil(b"\n\n")
                if auth != b"auth test\n\n":
                    raise AssertionError("incorrect auth")
                await send(b"Content-Type: command/reply\nReply-Text: +OK accepted\n\n")
                while True:
                    raw = await reader.readuntil(b"\n\n")
                    self.commands.append(raw)
                    if raw.startswith(b"event plain "):
                        self.event_writer = writer
                        await send(b"Content-Type: command/reply\nReply-Text: +OK\n\n")
                        self.event_ready.set()
                    elif raw.startswith(b"api "):
                        self.command_ready.set()
                        await self.release.wait()
                        body = b"+OK result"
                        await send(b"Content-Type: api/response\nContent-Length: " +
                                   str(len(body)).encode() + b"\n\n" + body)
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                self.tasks.discard(task)
                self.writers.discard(writer)
                writer.close()
                await writer.wait_closed()
        self.server = await asyncio.start_server(handler, "127.0.0.1", 0)
        self.client = LegacyESLClient("127.0.0.1", self.server.sockets[0].getsockname()[1],
                                      "test", timeout=1)
        self.addAsyncCleanup(self.cleanup_transport)
        await self.client.connect()
        await self.client.subscribe_events()
        await asyncio.wait_for(self.event_ready.wait(), 1)

    async def cleanup_transport(self):
        self.release.set()
        self.client.close()
        if self.client._event_task:
            await asyncio.gather(self.client._event_task, return_exceptions=True)
        self.server.close()
        await self.server.wait_closed()
        for writer in tuple(self.writers):
            writer.close()
        if self.tasks:
            await asyncio.gather(*tuple(self.tasks), return_exceptions=True)

    async def test_event_arrives_while_api_waits(self):
        command = asyncio.create_task(self.client.api("uuid_exists test"))
        try:
            await asyncio.wait_for(self.command_ready.wait(), 1)
            body = b"Event-Name: CHANNEL_ANSWER\nUnique-ID: test\n"
            self.event_writer.write(b"Content-Type: text/event-plain\nContent-Length: " +
                                    str(len(body)).encode() + b"\n\n" + body)
            await self.event_writer.drain()
            event = await self.client.read_event(timeout=.5)
            self.assertEqual(event["Unique-ID"], "test")
            self.assertFalse(command.done())
        finally:
            self.release.set()
            result = await command
        self.assertEqual(result, "+OK result")

    async def test_idle_timeout_does_not_destroy_partial_message(self):
        body = b"Event-Name: CHANNEL_HANGUP\nUnique-ID: test\n"
        self.event_writer.write(b"Content-Type: text/event-plain\nContent-Length: " +
                                str(len(body)).encode() + b"\n\n" + body[:10])
        await self.event_writer.drain()
        self.assertIsNone(await self.client.read_event(timeout=.02))
        self.event_writer.write(body[10:])
        await self.event_writer.drain()
        self.assertEqual((await self.client.read_event(timeout=.5))["Event-Name"], "CHANNEL_HANGUP")

    async def test_disconnect_invalidates_commands(self):
        self.event_writer.close()
        await self.event_writer.wait_closed()
        with self.assertRaises(ConnectionError):
            await self.client.read_event(timeout=.5)
        with self.assertRaises(ConnectionError):
            await self.client.api("uuid_exists test")

    async def test_cancelled_command_is_not_reused(self):
        command = asyncio.create_task(self.client.api("uuid_exists test"))
        await asyncio.wait_for(self.command_ready.wait(), 1)
        command.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await command
        with self.assertRaises(ConnectionError):
            await self.client.api("uuid_exists another")


class LegacyCallSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        from pathlib import Path
        from core.provider_state_store import ProviderStateStore
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = ProviderStateStore(Path(self.temp.name) / "staging.sqlite")
        self.store.initialize()

    async def exercise(self, *, mismatch=False, no_terminal=False):
        from core.legacy_call_session import run_one_call
        import re
        events = asyncio.Queue()
        started = []
        ended = []
        store = self.store
        class ESL:
            async def api(self, command):
                match = re.search(r"origination_uuid=([0-9a-f-]+)", command)
                self_uuid = match.group(1)
                with store.transaction() as state:
                    if state.active[0] != self_uuid:
                        raise AssertionError("originate before reservation")
                await events.put({"Event-Name": "CHANNEL_ANSWER", "Unique-ID": "foreign",
                                  "Call-Direction": "outbound", "variable_AI_Call": "1"})
                await events.put({"Event-Name": "CHANNEL_ANSWER", "Unique-ID": self_uuid,
                                  "Call-Direction": "outbound", "variable_AI_Call": "0"})
                own = {"Event-Name": "CHANNEL_ANSWER", "Unique-ID": self_uuid,
                       "Call-Direction": "outbound", "variable_AI_Call": "1"}
                await events.put(own)
                await events.put(own)
                if not no_terminal:
                    await events.put({"Event-Name": "CHANNEL_HANGUP", "Unique-ID": self_uuid})
                return "+OK " + ("00000000-0000-0000-0000-000000000001" if mismatch else self_uuid)
            async def read_event(self, timeout=1):
                try:
                    return await asyncio.wait_for(events.get(), timeout)
                except asyncio.TimeoutError:
                    return None
        class Handler:
            def __init__(self, uuid):
                started.append(uuid)
            async def run(self):
                await asyncio.Event().wait()
            def mark_ended(self):
                ended.append(True)
        self.started, self.ended = started, ended
        return await run_one_call(ESL(), store, "79000000000", "74210000000",
                                  "test", Handler, timeout_s=.3 if no_terminal else 2)

    async def test_only_reserved_uuid_started_once_and_terminal_releases(self):
        uuid = await self.exercise()
        self.assertEqual(self.started, [uuid])
        self.assertTrue(self.ended)
        with self.store.transaction() as state:
            self.assertIsNone(state.active)

    async def test_mismatched_originate_reply_keeps_reservation(self):
        with self.assertRaisesRegex(ConnectionError, "UUID mismatch"):
            await self.exercise(mismatch=True)
        with self.store.transaction() as state:
            self.assertIsNotNone(state.active)

    async def test_missing_hangup_keeps_reservation_and_blocks_redial(self):
        with self.assertRaises(asyncio.TimeoutError):
            await self.exercise(no_terminal=True)
        with self.store.transaction() as state:
            reserved = state.active
        self.assertIsNotNone(reserved)
        with self.assertRaisesRegex(RuntimeError, "unreconciled"):
            await self.exercise()
        with self.store.transaction() as state:
            self.assertEqual(state.active, reserved)


class FreeSwitchMediaBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import aiohttp
        from uuid import uuid4
        from core.freeswitch_media import MediaBridge
        self.commands = []
        self.http = aiohttp.ClientSession()
        self.bridge = None
        self.peer = None
        owner = self
        class ESL:
            async def api(self, cmd):
                owner.commands.append(cmd)
                if " start ws://" in cmd:
                    url = cmd.split()[3]
                    owner.peer = await owner.http.ws_connect(url, headers={
                        "Authorization": "Bearer " + owner.bridge.token})
                return "+OK"
        self.bridge = MediaBridge(ESL(), str(uuid4()), timeout_s=.5, max_in_frames=4)
        self.addAsyncCleanup(self.cleanup_bridge)
        await self.bridge.listen()
        await self.bridge.start()

    async def cleanup_bridge(self):
        if self.peer:
            await self.peer.close()
        if self.bridge:
            await self.bridge.close()
        await self.http.close()

    async def test_real_duplex_websocket_pcm_and_flush(self):
        from aiohttp import WSMsgType
        raw = bytes((7, 0)) * 160
        await self.peer.send_bytes(raw[:80])
        await self.peer.send_bytes(raw[80:])
        self.assertEqual(await self.bridge.receive(), raw)
        await self.bridge.write(raw)
        message = await self.peer.receive(timeout=1)
        self.assertEqual(message.type, WSMsgType.BINARY)
        self.assertEqual(message.data, raw)
        await self.bridge.flush()
        self.assertIn(f"uuid_audio_stream {self.bridge.uuid} break", self.commands)
        await self.peer.send_bytes(raw)
        self.assertEqual(await self.bridge.receive(), raw)

    async def test_duplicate_or_unauthorized_peer_rejected(self):
        import aiohttp
        url = f"http://127.0.0.1:{self.bridge.port}/media/{self.bridge.uuid}"
        for headers in ({}, {"Authorization": "Bearer " + self.bridge.token}):
            with self.assertRaises(aiohttp.WSServerHandshakeError) as error:
                await self.http.ws_connect(url, headers=headers)
            self.assertEqual(error.exception.status, 403)

    async def test_input_overflow_invalidates_route(self):
        await self.peer.send_bytes(bytes(320 * 5))
        await asyncio.wait_for(self.bridge.closed.wait(), 1)
        with self.assertRaises(ConnectionError):
            await self.bridge.receive()

    async def test_terminal_disables_playback_and_does_not_send_break(self):
        self.bridge.mark_terminal()
        await self.bridge.flush()
        self.assertFalse(any(c.endswith(" break") for c in self.commands))
        with self.assertRaises(ConnectionError):
            await self.bridge.write(bytes(320))


class DuplexConversationTests(unittest.IsolatedAsyncioTestCase):
    async def test_greeting_and_caller_turn_using_existing_contracts(self):
        from core.duplex_conversation import duplex_conversation
        from core.streaming_contracts import TELEPHONY_PCM, Recognition, SpokenDelta
        reply_finished = asyncio.Event()
        greeting_finished = asyncio.Event()
        frames = asyncio.Queue()
        calls = []
        class Media:
            input_format = TELEPHONY_PCM
            frames_in = frames_out = 0
            async def receive(self):
                frame = await frames.get()
                self.frames_in += 1
                return frame
            async def write(self, data):
                self.frames_out += 1
            async def flush(self):
                pass
        class STT:
            input_format = TELEPHONY_PCM
            async def recognize(self, audio):
                data = [x async for x in audio]
                calls.append(len(data))
                yield Recognition("Кондиционер", True)
        class LLM:
            async def generate(self, transcript):
                calls.append(transcript)
                yield SpokenDelta("Уточните площадь.")
        class TTS:
            output_format = TELEPHONY_PCM
            async def synthesize(self, text):
                spoken = "".join([x async for x in text])
                yield bytes(320)
                if "Добрый день" in spoken:
                    greeting_finished.set()
                else:
                    reply_finished.set()
        media = Media()
        task = asyncio.create_task(duplex_conversation(
            media, STT(), LLM(), TTS(), max_turns=1, pause_frames=5))
        try:
            await asyncio.wait_for(greeting_finished.wait(), 1)
            await asyncio.sleep(.01)
            voiced = bytes((0, 40)) * 160
            for _ in range(10):
                await frames.put(voiced)
            for _ in range(6):
                await frames.put(bytes(320))
            await asyncio.wait_for(reply_finished.wait(), 1)
            await asyncio.sleep(.01)
            await frames.put(bytes(320))
            result = await asyncio.wait_for(task, 1)
            self.assertEqual(result["turns"], 1)
            self.assertIn("Кондиционер", calls)
            self.assertEqual(media.frames_out, 2)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


class YandexDuplexTests(unittest.IsolatedAsyncioTestCase):
    def make_provider(self):
        from core.yandex_duplex import YandexDuplex
        return YandexDuplex("folder", "dummy-key", "speech-realtime-max-tts-live/latest", "test_voice")

    def ws(self):
        import aiohttp
        from types import SimpleNamespace
        class WS:
            def __init__(self):
                self.incoming = asyncio.Queue()
                self.sent = []
                self.sent_event = asyncio.Event()
            async def receive(self):
                event = await self.incoming.get()
                return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(event))
            async def send_json(self, event):
                self.sent.append(event)
                self.sent_event.set()
        return WS()

    async def test_exact_session_confirmation_required(self):
        provider = self.make_provider()
        ws = self.ws()
        settings = provider.config()["session"]
        await ws.incoming.put({"type": "session.created"})
        await ws.incoming.put({"type": "session.updated", "session": settings})
        await provider.configure(ws)
        self.assertEqual(ws.sent[0]["session"]["output_modalities"], ["audio"])
        self.assertEqual(ws.sent[0]["session"]["audio"]["input"]["format"]["rate"], 8000)
        self.assertEqual(ws.sent[0]["session"]["reasoning"], {"effort": "none"})
        self.assertEqual(ws.sent[0]["session"]["tools"], [])
        wrong = provider.config()["session"]
        wrong["audio"]["output"]["format"]["rate"] = 24000
        await ws.incoming.put({"type": "session.updated", "session": wrong})
        with self.assertRaisesRegex(ValueError, "PCM format"):
            await provider.configure(ws)

    async def test_provider_error_is_not_silently_ignored(self):
        provider = self.make_provider()
        ws = self.ws()
        await ws.incoming.put({"type": "error", "error": {"message": "secret provider detail"}})
        with self.assertRaisesRegex(ConnectionError, "^Yandex realtime error$"):
            await provider.configure(ws)

    async def test_incoming_audio_continues_and_stale_response_is_discarded(self):
        import base64
        provider = self.make_provider()
        ws = self.ws()
        started = asyncio.Event()
        flushed = asyncio.Event()
        delivered = asyncio.Event()
        input_audio = asyncio.Queue()
        old = bytes((7, 0)) * 160
        new = bytes((8, 0)) * 160
        class Media:
            def __init__(self):
                self.writes = []
            async def receive(self):
                return await input_audio.get()
            async def write(self, data):
                if data == old:
                    started.set()
                    await asyncio.Event().wait()
                self.writes.append(data)
                delivered.set()
            async def flush(self):
                flushed.set()
        media = Media()
        task = asyncio.create_task(provider.converse(ws, media))
        def delta(response, data):
            return {"type": "response.output_audio.delta", "response_id": response,
                    "delta": base64.b64encode(data).decode("ascii")}
        try:
            await ws.incoming.put({"type": "response.created", "response": {"id": "old"}})
            await ws.incoming.put(delta("old", old))
            await asyncio.wait_for(started.wait(), 1)
            await input_audio.put(bytes(320))
            async def wait_input():
                while not any(e["type"] == "input_audio_buffer.append" for e in ws.sent):
                    await asyncio.sleep(.005)
            await asyncio.wait_for(wait_input(), 1)
            await ws.incoming.put({"type": "input_audio_buffer.speech_started"})
            await asyncio.wait_for(flushed.wait(), 1)
            await ws.incoming.put(delta("old", old))
            await ws.incoming.put({"type": "response.done", "response": {"id": "old", "status": "cancelled"}})
            await ws.incoming.put({"type": "response.created", "response": {"id": "new"}})
            await ws.incoming.put(delta("new", new[:81]))
            await ws.incoming.put(delta("new", new[81:]))
            await ws.incoming.put({"type": "response.done", "response": {"id": "new", "status": "completed"}})
            await asyncio.wait_for(delivered.wait(), 1)
            self.assertEqual(media.writes, [new])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(provider.last_metrics["input_pcm_bytes"], 320)
        self.assertEqual(provider.last_metrics["discarded_provider_bytes"], 320)
        self.assertEqual(provider.last_metrics["interruptions"], 1)


class QualificationDialogueTests(unittest.TestCase):
    def make_dialogue(self):
        from core.sales_dialogue import QualificationDialogue
        return QualificationDialogue()

    def deliver(self, dialogue, text):
        result = dialogue.decide(text)
        dialogue.on_response_played()
        return result

    def test_complete_sales_intake_no_unconfirmed_booking(self):
        d = self.make_dialogue()
        d.greeting_played()
        for text in ("Да", "Кондиционер", "25 квадратных метров", "Хабаровск", "В январе", "Да, разрешаю"):
            self.deliver(d, text)
        self.assertTrue(d.terminal)
        result = d.summary()
        self.assertEqual(result["outcome"], "qualified_draft")
        self.assertEqual(result["captured_fields"], ["area", "city", "need", "timing"])
        self.assertTrue(result["contact_consent_observed"])
        self.assertFalse(result["crm_written"])
        self.assertFalse(result["appointment_booked"])
        self.assertFalse(result["price_confirmed"])

    def test_interrupted_question_cannot_grant_contact_consent(self):
        d = self.make_dialogue()
        d.greeting_played()
        d.decide("Хочу поговорить со специалистом")
        d.on_response_interrupted()
        d.decide("Да")
        self.assertFalse(d.contact_consent)
        self.assertFalse(d.terminal)
        d.on_response_played()
        d.decide("Да")
        self.assertTrue(d.contact_consent)

    def test_refusal_precedes_commercial_intent(self):
        d = self.make_dialogue()
        d.greeting_played()
        d.decide("Сколько стоит? Больше не звоните.")
        self.assertTrue(d.terminal)
        self.assertTrue(d.opt_out)
        self.assertFalse(d.contact_consent)

    def test_price_never_guessed_and_busy_is_not_callback_consent(self):
        d = self.make_dialogue()
        d.greeting_played()
        self.deliver(d, "Да")
        answer = self.deliver(d, "Сколько стоит монтаж?")
        self.assertNotRegex(answer, r"\d")
        self.assertEqual(d.stage, "need")
        self.assertFalse(d.terminal)
        d.decide("Я занят")
        self.assertEqual(d.outcome, "unavailable")
        self.assertFalse(d.contact_consent)


class PersistentSalesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        from pathlib import Path
        from uuid import uuid4
        from core.provider_state_store import ProviderStateStore
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "staging.sqlite"
        self.store = ProviderStateStore(self.path)
        self.store.initialize()
        self.uuid = str(uuid4())
        self.phone = "+79000000000"
        with self.store.transaction(contact_phone=self.phone) as state:
            state.active = (self.uuid, "local", "v1")

    async def test_opt_out_is_committed_before_speech_and_survives_restart(self):
        from core.sales_dialogue import QualificationDialogue
        from core.provider_state_store import ProviderStateStore
        async def persist(payload):
            await asyncio.to_thread(self.store.save_sales_snapshot, self.uuid, self.phone, payload)
        dialogue = QualificationDialogue(persist=persist)
        await dialogue.save()
        async for _ in dialogue.generate("Больше не звоните"):
            reopened = ProviderStateStore(self.path)
            self.assertTrue(reopened.sales_result(self.uuid)["snapshot"]["opt_out_requested"])
            with self.assertRaisesRegex(RuntimeError, "suppressed"):
                with reopened.transaction(contact_phone="89000000000"):
                    pass
        with self.store.transaction() as state:
            state.active = None
        self.assertTrue(self.store.sales_result(self.uuid)["terminal_confirmed"])
        with self.assertRaisesRegex(RuntimeError, "suppressed"):
            self.store.assert_contact_allowed(self.phone)

    async def test_failed_or_unowned_session_cannot_write_result(self):
        from uuid import uuid4
        with self.assertRaisesRegex(RuntimeError, "not reserved"):
            self.store.save_sales_snapshot(str(uuid4()), self.phone, {"opt_out_requested": False})
        self.store.save_sales_snapshot(self.uuid, self.phone, {"opt_out_requested": True})
        with self.assertRaisesRegex(RuntimeError, "invalid sales state"):
            self.store.save_sales_snapshot(self.uuid, self.phone, {"opt_out_requested": False})
        self.assertFalse(self.store.sales_result(self.uuid)["terminal_confirmed"])

    async def test_suppressed_number_never_reaches_originate(self):
        from core.legacy_call_session import run_one_call
        self.store.save_sales_snapshot(self.uuid, self.phone, {"opt_out_requested": True})
        with self.store.transaction() as state:
            state.active = None
        class ESL:
            async def api(self, command):
                raise AssertionError("suppressed contact reached originate")
        with self.assertRaisesRegex(RuntimeError, "suppressed"):
            await run_one_call(ESL(), self.store, "89000000000", "74210000000",
                               "test", lambda _: None)

    async def test_cancellation_waits_for_inflight_snapshot(self):
        from core.sales_dialogue import QualificationDialogue
        started = asyncio.Event()
        release = asyncio.Event()
        async def persist(payload):
            started.set()
            await release.wait()
            self.store.save_sales_snapshot(self.uuid, self.phone, payload)
        dialogue = QualificationDialogue(persist=persist)
        async def turn():
            return [x async for x in dialogue.generate("Не звоните")]
        task = asyncio.create_task(turn())
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.store.sales_result(self.uuid)["snapshot"]["opt_out_requested"])


class CommercialSourcesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import web
        from datetime import datetime, timezone
        from core.commercial_sources import CatalogClient, InstallationClient
        self.item = {"id": 12, "sku": "AC-12", "source": "WOOCOMMERCE",
                     "type": "simple", "stock_status": "instock", "purchasable": True,
                     "currency": "RUB", "price": "25000.00",
                     "observed_at": datetime.now(timezone.utc).isoformat()}
        self.installation = {"status": "preliminary", "currency": "RUB",
                             "final_price_confirmed": False, "tariff_version": "test-version",
                             "correlation_id": "test-calculation", "total": "12000.00",
                             "standard_price": "12000.00",
                             "items": [{"price": "10000.00", "total": "10000.00"},
                                       {"price": "2000.00", "total": "2000.00"}]}
        self.requests = []
        self.params = dict.fromkeys(("ours", "inverter", "power_on_external", "fasad",
            "dva_etapa", "drenazh_kanalizaciya", "pompa", "dostup_naruzhny",
            "need_vysota", "kabel_kanal", "vilka", "kronshtein"), False)
        self.params.update(dict.fromkeys(("steklopak_qty", "kabel_kanal_elements", "otv_kap", "otv_pereg"), 0))
        self.params.update(model="12", pipe_code="test", trassa_len=3,
                           shtroby=[], shtroby_drenazh=[], alpinist="нет")
        async def catalog(request):
            self.assertEqual(request.headers["Authorization"], "Bearer " + "t"*40)
            self.requests.append(request.query["q"])
            return web.json_response({"schema": "mp-catalog-v1", "lookup": "exact_sku",
                                      "complete": False, "records": [self.item]})
        async def calculate(request):
            self.requests.append(await request.json())
            return web.json_response(self.installation)
        app = web.Application()
        app.router.add_get("/wp-json/mp-ai/v1/catalog/search", catalog)
        app.router.add_post("/v1/installation/calculate", calculate)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        self.catalog = CatalogClient(url, "t"*40)
        self.calculator = InstallationClient(url, "t"*40)

    async def test_exact_fresh_price_and_scripted_voice_path(self):
        from core.sales_dialogue import QualificationDialogue
        dialogue = QualificationDialogue(catalog=self.catalog)
        dialogue.greeting_played()
        dialogue.decide("Да")
        dialogue.on_response_played()
        answer = "".join([x.text async for x in dialogue.generate("Цена модели AC-12?")])
        self.assertIn("25000 рублей", answer)
        self.assertIn("Монтаж рассчитывается отдельно", answer)
        self.assertEqual(self.requests, ["AC-12"])
        self.assertTrue(dialogue.snapshot()["catalog_price_observed"])
        self.assertFalse(dialogue.snapshot()["price_confirmed"])

    async def test_unavailable_or_stale_catalog_never_produces_price(self):
        from core.commercial_sources import CommercialUnavailable
        self.item["observed_at"] = "2020-01-01T00:00:00+00:00"
        with self.assertRaises(CommercialUnavailable):
            await self.catalog.price_by_sku("AC-12")
        from datetime import datetime, timezone
        self.item["observed_at"] = datetime.now(timezone.utc).isoformat()
        self.item["purchasable"] = False
        with self.assertRaises(CommercialUnavailable):
            await self.catalog.price_by_sku("AC-12")
        with self.assertRaises(CommercialUnavailable):
            await self.catalog.price_by_sku("customer phone 123")

    async def test_installation_complete_input_and_reconciled_rows(self):
        from core.commercial_sources import CommercialUnavailable
        result = await self.calculator.calculate(self.params)
        self.assertEqual(result["total"], "12000.00")
        self.assertEqual(result["tariff_version"], "test-version")
        self.assertEqual(self.requests, [self.params])
        self.installation["total"] = "11000.00"
        with self.assertRaisesRegex(CommercialUnavailable, "reconcile"):
            await self.calculator.calculate(self.params)

    async def test_partial_or_extra_installation_input_not_sent(self):
        for bad in ({"model": "12"}, {**self.params, "price": "1.00"}):
            with self.assertRaises(ValueError):
                await self.calculator.calculate(bad)
        self.assertEqual(self.requests, [])


    async def test_combined_estimate_reuses_existing_services_and_stays_unapproved(self):
        from core.commercial_sources import preliminary_total
        self.item.update(technical_verified=True,
                         technical_attributes={"model": "12", "inverter": False, "cooling_kw": 3.5})
        self.params["ours"] = True
        result = await preliminary_total(self.catalog, self.calculator, "AC-12", self.params)
        self.assertEqual(result["total"], "37000.00")
        self.assertEqual(result["installation"]["tariff_version"], "test-version")
        self.assertEqual(self.requests, ["AC-12", self.params, "AC-12"])
        for flag in ("auto_send_allowed", "final_price_confirmed", "margin_checked"):
            self.assertIs(result[flag], False)

    async def test_combined_incompatible_or_unverified_equipment_no_calculation(self):
        from core.commercial_sources import preliminary_total, CommercialUnavailable
        self.params["ours"] = True
        self.item.update(technical_verified=True,
                         technical_attributes={"model": "09", "inverter": False})
        with self.assertRaisesRegex(CommercialUnavailable, "compatibility"):
            await preliminary_total(self.catalog, self.calculator, "AC-12", self.params)
        self.assertEqual(self.requests, ["AC-12"])
        self.item["technical_verified"] = False
        with self.assertRaises(CommercialUnavailable):
            await preliminary_total(self.catalog, self.calculator, "AC-12", self.params)
        self.assertEqual(self.requests, ["AC-12", "AC-12"])

    async def test_combined_rejects_price_change_and_other_equipment_tariff(self):
        from core.commercial_sources import preliminary_total, CommercialUnavailable
        with self.assertRaisesRegex(ValueError, "our equipment"):
            await preliminary_total(self.catalog, self.calculator, "AC-12", self.params)
        self.assertEqual(self.requests, [])
        self.params["ours"] = True
        self.item.update(technical_verified=True,
                         technical_attributes={"model": "12", "inverter": False})
        owner = self
        class PriceChangingCalculator:
            async def calculate(self, data):
                result = await owner.calculator.calculate(data)
                owner.item["price"] = "26000.00"
                return result
        with self.assertRaisesRegex(CommercialUnavailable, "catalog changed"):
            await preliminary_total(self.catalog, PriceChangingCalculator(), "AC-12", self.params)

    async def test_combined_estimate_attached_only_to_confirmed_qualified_call(self):
        import tempfile
        from pathlib import Path
        from uuid import uuid4
        from core.commercial_sources import preliminary_total
        from core.provider_state_store import ProviderStateStore
        self.params["ours"] = True
        self.item.update(technical_verified=True,
                         technical_attributes={"model": "12", "inverter": False})
        quote = await preliminary_total(self.catalog, self.calculator, "AC-12", self.params)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "staging.sqlite"
            store = ProviderStateStore(path)
            store.initialize()
            uid = str(uuid4())
            phone = "+79000000000"
            with store.transaction(contact_phone=phone) as state:
                state.active = (uid, "local", "v1")
            store.save_sales_snapshot(uid, phone, {
                "outcome": "qualified_draft", "contact_consent_observed": True,
                "opt_out_requested": False, "dialogue_terminal": True})
            with self.assertRaisesRegex(RuntimeError, "terminal"):
                store.save_preliminary_total(uid, quote, self.params)
            with store.transaction() as state:
                state.active = None
            store.save_preliminary_total(uid, quote, self.params)
            saved = ProviderStateStore(path).preliminary_total(uid)
            self.assertEqual(saved["quote"]["total"], "37000.00")
            self.assertEqual(saved["operator_confirmed_parameters"], self.params)
            another = str(uuid4())
            with store.transaction(contact_phone=phone) as state:
                state.active = (another, "local", "v1")
            store.save_sales_snapshot(another, phone, {"opt_out_requested": True})
            with self.assertRaisesRegex(RuntimeError, "suppressed"):
                store.save_preliminary_total(uid, quote, self.params)
            with self.assertRaisesRegex(RuntimeError, "suppressed"):
                store.preliminary_total(uid)


class StagingCRMDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        from pathlib import Path
        from uuid import uuid4
        from core.provider_state_store import ProviderStateStore
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "staging.sqlite"
        self.store = ProviderStateStore(self.path)
        self.store.initialize()
        self.uid = str(uuid4())
        self.phone = "+79000000000"
        self.portal = "example.bitrix24.ru"
        with self.store.transaction(contact_phone=self.phone) as state:
            state.active = (self.uid, "local", "v1")
        self.store.save_sales_snapshot(self.uid, self.phone, {
            "outcome": "qualified_draft", "contact_consent_observed": True,
            "opt_out_requested": False, "dialogue_terminal": True,
            "answers": {"need": "Кондиционер", "area": "25 кв. м", "city": "Хабаровск"}})
        with self.store.transaction() as state:
            state.active = None
        owner = self
        class CRM:
            def __init__(self):
                self.mutations = 0
                self.phone = "+7 (900) 000-00-00"
                self.comment = None
                self.fail_after_write = False
                self.bindings = [{"CONTACT_ID": 10}]
            async def staging_call(self, portal, method, params):
                if portal != owner.portal:
                    raise RuntimeError("portal mismatch")
                if method == "crm.deal.get":
                    return {"ID": "20", "CLOSED": "N"}
                if method == "crm.deal.contact.items.get":
                    return self.bindings
                if method == "crm.contact.get":
                    return {"ID": "10", "PHONE": [{"VALUE": self.phone}]}
                if method == "crm.timeline.comment.add":
                    # The durable claim must already exist before mutation.
                    self.mutations += 1
                    self.comment = params["fields"]["COMMENT"]
                    if owner.store.crm_delivery(owner.uid)["status"] != "sending":
                        raise AssertionError("mutation before durable claim")
                    if self.fail_after_write:
                        raise TimeoutError("simulated lost response")
                    return 30
                if method == "crm.timeline.comment.get":
                    return {"ID": "30", "ENTITY_TYPE": "deal", "ENTITY_ID": "20",
                            "COMMENT": self.comment}
                raise AssertionError("unexpected CRM method")
        self.crm = CRM()

    async def test_only_one_comment_and_restarted_delivery_is_blocked(self):
        from core.crm_delivery import deliver
        from core.provider_state_store import ProviderStateStore
        result = await deliver(self.store, self.crm, self.uid, self.portal, "20")
        self.assertEqual(result["comment_id"], "30")
        self.assertIn(self.uid, self.crm.comment)
        self.assertIn("Хабаровск", self.crm.comment)
        self.assertEqual(self.store.crm_delivery(self.uid)["status"], "confirmed")
        with self.assertRaisesRegex(RuntimeError, "already claimed"):
            await deliver(ProviderStateStore(self.path), self.crm, self.uid, self.portal, "20")
        self.assertEqual(self.crm.mutations, 1)

    async def test_unknown_response_reconciled_without_resend(self):
        from core.crm_delivery import deliver, reconcile
        self.crm.fail_after_write = True
        with self.assertRaises(TimeoutError):
            await deliver(self.store, self.crm, self.uid, self.portal, "20")
        self.assertEqual(self.store.crm_delivery(self.uid)["status"], "sending")
        with self.assertRaisesRegex(RuntimeError, "already claimed"):
            await deliver(self.store, self.crm, self.uid, self.portal, "20")
        original = self.crm.comment
        self.crm.comment = "unrelated comment"
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            await reconcile(self.store, self.crm, self.uid, self.portal, "30")
        self.crm.comment = original
        result = await reconcile(self.store, self.crm, self.uid, self.portal, "30")
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(self.crm.mutations, 1)

    async def test_wrong_phone_and_ambiguous_contact_block_mutation(self):
        from core.crm_delivery import deliver
        self.crm.phone = "+79000000001"
        with self.assertRaisesRegex(RuntimeError, "phone does not match"):
            await deliver(self.store, self.crm, self.uid, self.portal, "20")
        self.crm.phone = self.phone
        self.crm.bindings.append({"CONTACT_ID": 11})
        with self.assertRaisesRegex(RuntimeError, "ambiguous"):
            await deliver(self.store, self.crm, self.uid, self.portal, "20")
        self.assertEqual(self.crm.mutations, 0)
        self.assertIsNone(self.store.crm_delivery(self.uid))

    async def test_concurrent_deliveries_only_one_mutation(self):
        from core.crm_delivery import deliver
        async def attempt():
            try:
                await deliver(self.store, self.crm, self.uid, self.portal, "20")
                return True
            except RuntimeError as exc:
                if "already claimed" not in str(exc):
                    raise
                return False
        results = await asyncio.gather(attempt(), attempt())
        self.assertEqual(sum(results), 1)
        self.assertEqual(self.crm.mutations, 1)

    async def test_later_opt_out_blocks_delivery(self):
        from uuid import uuid4
        from core.crm_delivery import deliver
        other = str(uuid4())
        with self.store.transaction(contact_phone=self.phone) as state:
            state.active = (other, "local", "v1")
        self.store.save_sales_snapshot(other, self.phone, {"opt_out_requested": True})
        with self.store.transaction() as state:
            state.active = None
        with self.assertRaisesRegex(RuntimeError, "suppressed"):
            await deliver(self.store, self.crm, self.uid, self.portal, "20")
        self.assertEqual(self.crm.mutations, 0)


class IntegratedStagingBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        from pathlib import Path
        from core.provider_state_store import ProviderStateStore
        from core.voice_budget import VoiceBudget
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "staging.sqlite"
        self.store = ProviderStateStore(self.path)
        self.store.initialize()
        self.budget = VoiceBudget(self.path)
        self.budget.configure_period("test", 10_000_000)
        self.hold = ("test", "approved-v1", 6_000_000)

    async def test_budget_rejects_before_provider_or_originate(self):
        from core.legacy_call_session import run_one_call
        from core.voice_budget import BudgetExceeded
        self.budget.reserve("previous", "test", "approved-v1", 5_000_000)
        class ESL:
            async def api(self, command):
                raise AssertionError("originate after budget denial")
        async def prepare(uid):
            raise AssertionError("paid setup after budget denial")
        with self.assertRaises(BudgetExceeded):
            await run_one_call(ESL(), self.store, "79000000000", "74210000000",
                               "test", lambda _: None, budget_hold=self.hold, prepare=prepare)
        with self.store.transaction() as state:
            self.assertIsNone(state.active)
        self.assertEqual(self.budget.summary("test")["reserved_micro"], 5_000_000)

    async def test_prepare_failure_retains_both_holds_after_restart(self):
        from core.legacy_call_session import run_one_call
        from core.provider_state_store import ProviderStateStore
        from core.voice_budget import VoiceBudget
        owner = self
        class ESL:
            async def api(self, command):
                raise AssertionError("originate after failed preparation")
        async def prepare(uid):
            with owner.store.transaction() as state:
                self.assertEqual(state.active[0], uid)
            self.assertEqual(owner.budget.summary("test")["reserved_micro"], 6_000_000)
            raise ConnectionError("cloud unavailable")
        with self.assertRaises(ConnectionError):
            await run_one_call(ESL(), self.store, "79000000000", "74210000000",
                               "test", lambda _: None, budget_hold=self.hold, prepare=prepare)
        with ProviderStateStore(self.path).transaction() as state:
            uid = state.active[0]
        self.assertEqual(VoiceBudget(self.path).summary("test")["unresolved"], 1)
        with self.assertRaisesRegex(RuntimeError, "terminal"):
            self.budget.settle(uid, "approved-v1", 0, require_terminal=True)

    async def test_terminal_call_retains_estimated_hold_until_reconciled(self):
        from core.legacy_call_session import run_one_call
        import re
        events = asyncio.Queue()
        class ESL:
            async def api(self, command):
                uid = re.search(r"origination_uuid=([0-9a-f-]+)", command).group(1)
                await events.put({"Event-Name": "CHANNEL_HANGUP", "Unique-ID": uid})
                return "+OK " + uid
            async def read_event(self, timeout=1):
                try:
                    return await asyncio.wait_for(events.get(), timeout)
                except asyncio.TimeoutError:
                    return None
        uid = await run_one_call(ESL(), self.store, "79000000000", "74210000000",
                                 "test", lambda _: None, budget_hold=self.hold, timeout_s=2)
        with self.store.transaction() as state:
            self.assertIsNone(state.active)
        self.assertEqual(self.budget.summary("test")["reserved_micro"], 6_000_000)
        self.budget.settle(uid, "approved-v1", 7_000_000, require_terminal=True)
        result = self.budget.summary("test")
        self.assertEqual(result["settled_micro"], 7_000_000)
        self.assertEqual(result["available_micro"], 3_000_000)
        self.assertEqual(result["unresolved"], 0)

    async def test_concurrent_budgeted_reservations_cannot_leave_orphan_hold(self):
        from uuid import uuid4
        def attempt():
            try:
                with self.store.transaction(contact_phone="79000000000",
                                            budget_hold=self.hold) as state:
                    if state.active is not None:
                        raise RuntimeError("slot occupied")
                    state.active = (str(uuid4()), "local", "v1")
                return True
            except RuntimeError as exc:
                if str(exc) != "slot occupied":
                    raise
                return False
        results = await asyncio.gather(asyncio.to_thread(attempt), asyncio.to_thread(attempt))
        self.assertEqual(sum(results), 1)
        self.assertEqual(self.budget.summary("test")["unresolved"], 1)
        self.assertEqual(self.budget.summary("test")["reserved_micro"], 6_000_000)


class PersistentStagingQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        import time
        from pathlib import Path
        from core.provider_state_store import ProviderStateStore
        from core.voice_budget import VoiceBudget
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "staging.sqlite"
        self.store = ProviderStateStore(self.path)
        self.store.initialize()
        self.budget = VoiceBudget(self.path)
        self.budget.configure_period("test", 10_000_000)
        self.hold = ("test", "approved-v1", 6_000_000)
        self.phone = "+79000000000"
        self.profile = "duplex_probe"
        self.now = int(time.time())

    def enqueue(self, phone=None, *, start=None, end=None):
        return self.store.enqueue_test_call(phone or self.phone, self.profile, self.hold,
                    self.now - 1 if start is None else start,
                    self.now + 600 if end is None else end)

    async def test_persistent_job_selection_and_atomic_completion(self):
        import re
        import sqlite3
        from core.provider_state_store import ProviderStateStore
        from core.legacy_call_session import run_one_call
        job = self.enqueue()
        with self.assertRaises(sqlite3.IntegrityError):
            self.enqueue("89000000000")
        reopened = ProviderStateStore(self.path)
        self.assertEqual(reopened.next_test_call(self.profile)["job_id"], job)
        self.assertIsNone(reopened.next_test_call("duplex_yandex"))
        events = asyncio.Queue()
        owner = self
        class ESL:
            async def api(self, command):
                uid = re.search(r"origination_uuid=([0-9a-f-]+)", command).group(1)
                row = reopened.queue_status()["jobs"][0]
                owner.assertEqual(row["status"], "claimed")
                owner.assertEqual(row["session_uuid"], uid)
                owner.assertEqual(owner.budget.summary("test")["reserved_micro"], 6_000_000)
                await events.put({"Event-Name": "CHANNEL_HANGUP", "Unique-ID": uid})
                return "+OK " + uid
            async def read_event(self, timeout=1):
                try:
                    return await asyncio.wait_for(events.get(), timeout)
                except asyncio.TimeoutError:
                    return None
        uid = await run_one_call(ESL(), reopened, self.phone, "74210000000",
                      "test", lambda _: None, profile_id=self.profile, budget_hold=self.hold,
                      queue_job=job, timeout_s=2)
        row = reopened.queue_status()["jobs"][0]
        self.assertEqual(row["status"], "terminal")
        self.assertEqual(row["session_uuid"], uid)
        self.assertIsNone(reopened.next_test_call(self.profile))
        self.assertEqual(self.budget.summary("test")["unresolved"], 1)

    async def test_budget_denial_keeps_job_pending_and_no_slot(self):
        from core.legacy_call_session import run_one_call
        from core.voice_budget import BudgetExceeded
        job = self.enqueue()
        self.budget.reserve("previous", "test", "approved-v1", 5_000_000)
        class ESL:
            async def api(self, command):
                raise AssertionError("originate after budget denial")
        with self.assertRaises(BudgetExceeded):
            await run_one_call(ESL(), self.store, self.phone, "74210000000",
                 "test", lambda _: None, profile_id=self.profile, budget_hold=self.hold, queue_job=job)
        self.assertEqual(self.store.queue_status()["jobs"][0]["status"], "pending")
        with self.store.transaction() as state:
            self.assertIsNone(state.active)
        self.assertEqual(self.budget.summary("test")["reserved_micro"], 5_000_000)

    async def test_failed_preparation_retains_claim_and_prevents_requeue(self):
        from core.legacy_call_session import run_one_call
        from core.provider_state_store import ProviderStateStore
        job = self.enqueue()
        class ESL:
            async def api(self, command):
                raise AssertionError("originate after setup failure")
        async def fail(uid):
            raise ConnectionError("setup failed")
        with self.assertRaises(ConnectionError):
            await run_one_call(ESL(), self.store, self.phone, "74210000000",
                 "test", lambda _: None, profile_id=self.profile, budget_hold=self.hold,
                 queue_job=job, prepare=fail)
        reopened = ProviderStateStore(self.path)
        self.assertIsNone(reopened.next_test_call(self.profile))
        self.assertEqual(reopened.queue_status()["jobs"][0]["status"], "claimed")
        with self.assertRaisesRegex(RuntimeError, "pending"):
            reopened.cancel_test_call(job)

    async def test_future_expired_cancelled_and_suppressed_jobs_not_selected(self):
        from uuid import uuid4
        future = self.enqueue(start=self.now+300, end=self.now+600)
        self.assertIsNone(self.store.next_test_call(self.profile))
        self.store.cancel_test_call(future)
        self.enqueue(start=self.now-40, end=self.now-1)
        self.assertIsNone(self.store.next_test_call(self.profile))
        self.assertEqual(self.store.queue_status()["expired_pending"], 1)
        phone = "+79000000001"
        self.enqueue(phone)
        uid = str(uuid4())
        with self.store.transaction(contact_phone=phone) as state:
            state.active = (uid, "local", "v1")
        self.store.save_sales_snapshot(uid, phone, {"opt_out_requested": True})
        with self.store.transaction() as state:
            state.active = None
        self.assertIsNone(self.store.next_test_call(self.profile))

    async def test_changed_budget_or_phone_rolls_back_entire_claim(self):
        from core.legacy_call_session import run_one_call
        job = self.enqueue()
        class ESL:
            async def api(self, command):
                raise AssertionError("originate after changed job")
        with self.assertRaisesRegex(RuntimeError, "queued job unavailable"):
            await run_one_call(ESL(), self.store, "+79000000001", "74210000000",
                 "test", lambda _: None, profile_id=self.profile, budget_hold=self.hold, queue_job=job)
        with self.store.transaction() as state:
            self.assertIsNone(state.active)
        self.assertEqual(self.budget.summary("test")["unresolved"], 0)
        self.assertEqual(self.store.next_test_call(self.profile)["job_id"], job)


if __name__ == "__main__":
    unittest.main()
