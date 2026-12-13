"""Offline regression tests: no cloud credentials, SIP trunk or paid calls."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from core.esl_client import ESLClient, ESLMessage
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


if __name__ == "__main__":
    unittest.main()
