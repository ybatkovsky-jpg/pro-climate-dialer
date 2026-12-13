"""Offline regression tests: no cloud credentials, SIP trunk or paid calls."""
import asyncio
import json
import os
import tempfile
import stat
import unittest
from unittest.mock import AsyncMock, patch

from core.esl_client import ESLClient, ESLMessage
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


if __name__ == "__main__":
    unittest.main()
