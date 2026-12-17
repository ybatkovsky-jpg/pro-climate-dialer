"""YandexDuplex accepts an approved system prompt."""
import asyncio
import json
from types import SimpleNamespace

import aiohttp
import pytest

from core.yandex_duplex import DEFAULT_INSTRUCTIONS, YandexDuplex


def test_custom_instructions_reach_the_realtime_session():
    provider = YandexDuplex(
        "folder", "offline-key", "speech-realtime-max-tts-live/latest",
        "sofia", instructions="Утверждённый промпт сценария.",
    )
    assert provider.config()["session"]["instructions"] == "Утверждённый промпт сценария."


def test_live_tts_speed_reaches_the_realtime_session():
    provider = YandexDuplex(
        "folder", "offline-key", "speech-realtime-max-tts-live/latest", "sofia",
        instructions="Проверка.",
        speed=1.1,
    )
    assert provider.config()["session"]["audio"]["output"]["speed"] == 1.1


def test_absent_instructions_keep_the_default_prompt():
    provider = YandexDuplex(
        "folder", "offline-key", "speech-realtime-max-tts-live/latest", "sofia"
    )
    assert provider.config()["session"]["instructions"] == DEFAULT_INSTRUCTIONS


@pytest.mark.parametrize("value", ["", "   ", 123], ids=["empty", "whitespace", "non-string"])
def test_invalid_instructions_are_rejected(value):
    with pytest.raises(ValueError):
        YandexDuplex("folder", "offline-key", "model", "sofia", instructions=value)


def test_instructions_length_limit():
    with pytest.raises(ValueError):
        YandexDuplex(
            "folder", "offline-key", "model", "sofia", instructions="x" * 64001
        )


def test_end_call_tool_is_opt_in():
    provider = YandexDuplex(
        "folder", "offline-key", "speech-realtime-max-tts-live/latest", "sofia"
    )
    assert provider.config()["session"]["tools"] == []
    provider = YandexDuplex(
        "folder", "offline-key", "speech-realtime-max-tts-live/latest", "sofia",
        end_call_tool=True,
    )
    tools = provider.config()["session"]["tools"]
    assert tools[0]["name"] == "end_call"


class _FakeWS:
    def __init__(self, events):
        self.incoming = asyncio.Queue()
        for event in events:
            self.incoming.put_nowait(event)
        self.sent = []
        self.received = 0

    async def receive(self):
        self.received += 1
        event = await self.incoming.get()
        return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(event))

    async def send_json(self, event):
        self.sent.append(event)


async def test_configure_waits_for_the_requested_voice_update():
    provider = YandexDuplex(
        "folder", "offline-key", "speech-realtime-max-tts-live/latest",
        "sofia", instructions="Утверждённый промпт.",
    )
    default_session = provider.config()["session"]
    default_session["audio"]["input"]["format"]["rate"] = None
    default_session["audio"]["output"]["format"]["rate"] = None
    default_session["audio"]["output"]["voice"] = "denis"
    default_session["output_modalities"] = ["text", "audio"]
    desired_session = provider.config()["session"]
    desired_session["audio"]["input"]["format"]["rate"] = None
    desired_session["audio"]["output"]["format"]["rate"] = None
    desired_session["output_modalities"] = ["text", "audio"]
    ws = _FakeWS([
        {"type": "session.updated", "session": default_session},
        {"type": "session.updated", "session": desired_session},
    ])
    await provider.configure(ws)
    assert ws.received == 2
    assert ws.sent[0]["type"] == "session.update"


async def test_converse_treats_a_normal_media_hangup_as_clean():
    from core.freeswitch_media import MediaTransportError

    class Media:
        async def receive(self):
            raise MediaTransportError("media_closed")

        async def write(self, pcm):
            raise AssertionError("unexpected audio")

        async def flush(self):
            raise AssertionError("unexpected flush")

    class WS:
        async def send_json(self, event):
            assert event["type"] == "response.create"

        async def receive(self):
            await asyncio.Event().wait()

    provider = YandexDuplex(
        "folder", "offline-key", "speech-realtime-max-tts-live/latest", "sofia"
    )
    await provider.converse(WS(), Media())
    assert provider.last_metrics["output_pcm_bytes"] == 0


async def test_end_call_tool_finishes_conversation_after_playback():
    class Media:
        async def receive(self):
            await asyncio.Event().wait()

        async def write(self, pcm):
            raise AssertionError("unexpected audio")

        async def flush(self):
            raise AssertionError("unexpected flush")

    class WS:
        def __init__(self):
            self.incoming = asyncio.Queue()
            for event in [
                {"type": "response.created", "response": {"id": "r1"}},
                {"type": "response.function_call_arguments.done",
                 "name": "end_call", "arguments": json.dumps({"outcome": "completed"})},
                {"type": "response.output_item.done",
                 "item": {"type": "function_call", "name": "end_call",
                          "arguments": json.dumps({"outcome": "completed"})}},
                {"type": "response.done",
                 "response": {"id": "r1", "status": "completed"}},
            ]:
                self.incoming.put_nowait(event)

        async def send_json(self, event):
            assert event["type"] == "response.create"

        async def receive(self):
            event = await self.incoming.get()
            return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(event))

    provider = YandexDuplex(
        "folder", "offline-key", "speech-realtime-max-tts-live/latest", "sofia",
        end_call_tool=True,
    )
    await provider.converse(WS(), Media())
    assert provider.ended_outcome == "completed"
    assert provider.last_metrics["ended_outcome"] == "completed"
