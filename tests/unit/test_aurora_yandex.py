"""Offline audio-loop test for the Aurora controller.

The WebSocket is scripted, but the controller's real task group, audio tail
handling, transcript overrides, acknowledgments and terminal hangup signal are
all exercised. No provider credentials or telephone call are used.
"""
import asyncio
import base64
import json
from types import SimpleNamespace

import aiohttp

from core.aurora_dialogue import AuroraDialogue
from core.aurora_yandex import AuroraYandex


def _speech_events(response_id):
    return [
        {"type": "response.created", "response": {"id": response_id}},
        {
            "type": "response.output_audio.delta",
            "response_id": response_id,
            "delta": base64.b64encode(bytes(320)).decode("ascii"),
        },
        {
            "type": "response.done",
            "response": {"id": response_id, "status": "completed"},
        },
    ]


def _route_events(response_id, transcript, model_intent, call_id):
    return [
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": transcript,
        },
        *_route_response_events(response_id, model_intent, call_id),
    ]


def _route_response_events(response_id, model_intent, call_id):
    return [
        {"type": "response.created", "response": {"id": response_id}},
        {
            "type": "response.function_call_arguments.done",
            "name": "route",
            "arguments": json.dumps({"intent": model_intent}),
            "call_id": call_id,
        },
        {
            "type": "response.output_item.done",
            "item": {
                "type": "function_call",
                "name": "route",
                "call_id": call_id,
                "arguments": json.dumps({"intent": model_intent}),
            },
        },
        {
            "type": "response.done",
            "response": {"id": response_id, "status": "completed"},
        },
    ]


class _WS:
    def __init__(self, events):
        self.incoming = asyncio.Queue()
        for event in events:
            self.incoming.put_nowait(event)
        self.sent = []

    async def receive(self):
        event = await self.incoming.get()
        return SimpleNamespace(
            type=aiohttp.WSMsgType.TEXT, data=json.dumps(event)
        )

    async def send_json(self, event):
        self.sent.append(event)


class _Media:
    async def receive(self):
        await asyncio.sleep(0.01)
        return bytes(320)

    async def write(self, pcm):
        assert len(pcm) <= 320

    async def flush(self):
        return None


async def test_converse_uses_transcript_hints_acknowledgments_and_finishes():
    events = []
    events += _route_events("r1", "Алло!", "start", "c1")
    events += _speech_events("r2")
    events += _route_events(
        "r3", "Так себе, Аврора. Тебя можно перебивать?", "mood_negative", "c2"
    )
    events += _speech_events("r4")
    events += _route_events("r5", "Да, удобно, слушаю вас.", "unknown", "c3")
    events += _speech_events("r6")
    events += _route_events(
        "r7", "Да, очень интересно.", "unknown", "c4"
    )
    events += _speech_events("r8")
    events += _route_events("r9", "Нет.", "unknown", "c5")
    events += _speech_events("r10")

    ws = _WS(events)
    dialogue = AuroraDialogue()
    controller = AuroraYandex(
        "folder", "offline-key",
        "speech-realtime-max-tts-live/latest", "sofia",
        dialogue=dialogue,
    )
    await controller.converse(ws, _Media())

    assert controller.ended_outcome == "completed"
    assert controller.last_metrics["route_intents"] == [
        "start",
        "can_interrupt_mood_negative",
        "available",
        "interested",
        "contacts_no",
    ]
    assert controller.last_metrics["output_pcm_bytes"] == 1600

    instructions = [
        event["session"]["instructions"]
        for event in ws.sent
        if event["type"] == "session.update"
    ]
    assert any(
        "Понимаю, что настроение не самое бодрое" in text
        for text in instructions
    )
    assert any(
        "Отлично!" in text and "Коммунистическая партия" in text
        for text in instructions
    )
    assert any(
        "Ага, поняла!" in text and "Прекрасно, товарищ!" in text
        for text in instructions
    )
    assert any(
        "Поняла вас." in text and "До свидания!" in text
        for text in instructions
    )


async def test_late_short_transcript_overrides_router_before_decision():
    events = [
        {"type": "input_audio_buffer.speech_started"},
        *_route_response_events("r1", "start", "c1"),
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "Алло!",
        },
        *_speech_events("r2"),
        # A transcript for the opening turn may arrive late. It must be
        # discarded when speech for the next turn starts.
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "Алло!",
        },
        {"type": "input_audio_buffer.speech_started"},
        *_route_response_events("r3", "available", "c2"),
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "Нет.",
        },
        *_speech_events("r4"),
    ]

    ws = _WS(events)
    controller = AuroraYandex(
        "folder", "offline-key",
        "speech-realtime-max-tts-live/latest", "sofia",
        dialogue=AuroraDialogue(),
    )
    await controller.converse(ws, _Media())

    assert controller.ended_outcome == "busy"
    assert controller.last_metrics["route_intents"] == ["start", "busy"]
    trace = controller.last_metrics["route_trace"]
    assert trace[1]["model_intent"] == "available"
    assert trace[1]["transcript"] == "Нет."
    assert trace[1]["transcript_hint"] == "busy"
    assert trace[1]["used_intent"] == "busy"

    instructions = [
        event["session"]["instructions"]
        for event in ws.sent
        if event["type"] == "session.update"
    ]
    assert any("Не буду отвлекать" in text for text in instructions)
    assert not any("Коммунистическая партия" in text for text in instructions)
