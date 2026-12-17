"""Audio/WebSocket runner for the deterministic Aurora dialogue.

The controller has two explicit modes:
  * listen: the model is only a route classifier and must call route(intent);
  * speak: tools are disabled and the model renders one approved script line.

Browser-style free dialogue is deliberately not used. The caller never talks
over the bot because input is gated while a scripted line is playing.
"""
import asyncio
import base64
import json

from .audio_playback import AudioPlayback
from .yandex_duplex import YandexDuplex


class _DialogueFinished(Exception):
    def __init__(self, outcome):
        self.outcome = outcome
        super().__init__(outcome)


def _clean_media_end(exc):
    if isinstance(exc, BaseExceptionGroup):
        return all(_clean_media_end(item) for item in exc.exceptions)
    return getattr(exc, "media_reason", None) == "media_closed"


def _dialogue_finished(exc):
    if isinstance(exc, BaseExceptionGroup):
        for item in exc.exceptions:
            found = _dialogue_finished(item)
            if found is not None:
                return found
        return None
    return exc if isinstance(exc, _DialogueFinished) else None


class AuroraYandex(YandexDuplex):
    def __init__(self, folder, key, model, voice, *, dialogue):
        self.dialogue = dialogue
        self.last_opt_out = False
        super().__init__(
            folder, key, model, voice,
            instructions=dialogue.router_instruction(),
            echo_guard=True,
            tools=dialogue.router_tools(),
            vad_silence_ms=700,
            speed=1.1,
        )

    async def converse(self, ws, media):
        playback = AudioPlayback(media.write, max_bytes=512000, timeout=2)
        playback.start()
        self.ended_outcome = None
        self.last_opt_out = False
        loop = asyncio.get_running_loop()
        mode = "listen"
        listen_after = 0.0
        input_bytes = 0
        dropped_input_bytes = 0
        output_bytes = 0
        responses = 0
        user_transcripts = 0
        assistant_transcripts = 0
        route_intents = []
        route_trace = []
        current_response = None
        route_call = None
        speech_action = None
        audio_tail = b""
        last_user_transcript = ""
        assistant_texts = []

        async def send_input():
            nonlocal input_bytes, dropped_input_bytes, mode, listen_after
            while True:
                pcm = await media.receive()
                if not isinstance(pcm, bytes) or len(pcm) != 320:
                    raise ValueError("invalid telephone PCM frame")
                now = loop.time()
                if mode != "listen" or now < listen_after:
                    dropped_input_bytes += len(pcm)
                    continue
                await asyncio.wait_for(ws.send_json({
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(pcm).decode("ascii"),
                }), 2)
                input_bytes += len(pcm)

        async def receive_output():
            nonlocal mode, listen_after, output_bytes, responses
            nonlocal user_transcripts, assistant_transcripts
            nonlocal current_response, route_call, speech_action, audio_tail
            nonlocal last_user_transcript
            transcript_ready = False
            while True:
                event = await self.event(ws)
                kind = event["type"]
                if kind == "session.updated":
                    continue
                if kind == "input_audio_buffer.speech_started":
                    # Half-duplex: input is gated during scripted speech.
                    # A new utterance must not reuse the previous ASR result.
                    last_user_transcript = ""
                    transcript_ready = False
                    continue
                if kind == "response.created":
                    identifier = event.get("response", {}).get("id")
                    if not isinstance(identifier, str) or not identifier:
                        raise ValueError("invalid Yandex response id")
                    current_response = identifier
                    audio_tail = b""
                    responses += 1
                    continue
                if kind == "response.function_call_arguments.done":
                    if event.get("name") != "route":
                        raise ValueError("unexpected Yandex tool")
                    try:
                        arguments = json.loads(event.get("arguments") or "{}")
                    except (TypeError, ValueError):
                        raise ValueError("invalid route arguments") from None
                    intent = arguments.get("intent") if isinstance(arguments, dict) else None
                    if not isinstance(intent, str) or not intent:
                        raise ValueError("invalid route intent")
                    route_call = {
                        "call_id": (event.get("call_id")
                                    or (route_call.get("call_id") if route_call else "")),
                        "intent": intent,
                    }
                    continue
                if kind == "response.function_call_arguments.delta":
                    continue
                if kind == "response.output_item.done":
                    item = event.get("item", {})
                    if item.get("type") == "function_call":
                        if item.get("name") != "route":
                            raise ValueError("unexpected Yandex tool")
                        if route_call is not None and not route_call.get("call_id"):
                            route_call["call_id"] = item.get("call_id") or ""
                    continue
                if kind == "conversation.item.input_audio_transcription.completed":
                    if isinstance(event.get("transcript"), str):
                        user_transcripts += 1
                        last_user_transcript = event["transcript"]
                        transcript_ready = True
                    continue
                if kind == "response.output_audio_transcript.done":
                    if isinstance(event.get("transcript"), str):
                        assistant_transcripts += 1
                        assistant_texts.append(event["transcript"])
                    continue
                if kind == "response.output_audio.delta":
                    if (mode == "speak" and current_response is not None
                            and event.get("response_id") == current_response):
                        encoded = event.get("delta")
                        if not isinstance(encoded, str) or len(encoded) > 262144:
                            raise ValueError("invalid Yandex audio delta")
                        raw = base64.b64decode(encoded, validate=True)
                        data = audio_tail + raw
                        size = len(data) - len(data) % 320
                        for offset in range(0, size, 320):
                            playback.submit(data[offset:offset+320])
                        audio_tail = data[size:]
                        output_bytes += len(raw)
                    continue
                if kind == "response.done":
                    response = event.get("response", {})
                    if response.get("id") != current_response:
                        continue
                    if response.get("status") in ("failed", "incomplete"):
                        raise ConnectionError("Yandex response did not complete")
                    current_response = None
                    if mode == "listen":
                        if not transcript_ready:
                            # A short word such as «нет» can reach the router
                            # before its ASR transcript is published. Wait for
                            # that transcript briefly instead of trusting a
                            # stale/unclassified route decision.
                            deadline = loop.time() + 0.9
                            while not transcript_ready:
                                remaining = deadline - loop.time()
                                if remaining <= 0:
                                    break
                                try:
                                    wait_event = await asyncio.wait_for(
                                        self.event(ws), remaining
                                    )
                                except asyncio.TimeoutError:
                                    break
                                wait_kind = wait_event.get("type")
                                if wait_kind == "input_audio_buffer.speech_started":
                                    last_user_transcript = ""
                                    transcript_ready = False
                                elif wait_kind == (
                                    "conversation.item.input_audio_transcription.completed"
                                ):
                                    if isinstance(wait_event.get("transcript"), str):
                                        user_transcripts += 1
                                        last_user_transcript = wait_event["transcript"]
                                        transcript_ready = True
                        model_intent = route_call["intent"] if route_call else "unknown"
                        transcript_intent = (
                            self.dialogue.classify_transcript(last_user_transcript)
                            if transcript_ready and last_user_transcript else None
                        )
                        intent = model_intent
                        if transcript_intent is not None:
                            intent = transcript_intent
                        route_trace.append({
                            "transcript": last_user_transcript,
                            "transcript_ready": transcript_ready,
                            "model_intent": model_intent,
                            "transcript_hint": transcript_intent,
                            "used_intent": intent,
                        })
                        last_user_transcript = ""
                        transcript_ready = False
                        call_id = route_call.get("call_id") if route_call else ""
                        if call_id:
                            await asyncio.wait_for(ws.send_json({
                                "type": "conversation.item.create",
                                "item": {
                                    "type": "function_call_output",
                                    "call_id": call_id,
                                    "output": json.dumps({"ok": True}),
                                },
                            }), 2)
                        route_call = None
                        route_intents.append(intent)
                        action = self.dialogue.handle_route(intent)
                        if action.opt_out:
                            self.last_opt_out = True
                        acknowledgment = self.dialogue.acknowledgment(intent, action)
                        speech_text = (
                            f"{acknowledgment} {action.text}"
                            if acknowledgment else action.text
                        )
                        speech_action = action
                        mode = "speak"
                        await asyncio.wait_for(ws.send_json({
                            "type": "session.update",
                            "session": {
                                "type": "realtime",
                                "instructions": self.dialogue.speech_instruction(speech_text),
                                "tools": [],
                            },
                        }), 2)
                        await asyncio.sleep(0.2)
                        await asyncio.wait_for(
                            ws.send_json({"type": "response.create"}), 2
                        )
                        continue
                    if audio_tail:
                        if len(audio_tail) % 2:
                            raise ValueError("truncated Yandex PCM sample")
                        playback.submit(audio_tail)
                        audio_tail = b""
                    if speech_action is not None and speech_action.terminal:
                        while playback.pending_bytes > 0:
                            await asyncio.sleep(0.02)
                        await asyncio.sleep(0.25)
                        self.ended_outcome = speech_action.outcome
                        raise _DialogueFinished(speech_action.outcome)
                    # Let Yandex learn the next router instructions while the
                    # final scripted audio is still draining. This shortens the
                    # deaf window before the caller's answer can be accepted.
                    await asyncio.wait_for(ws.send_json({
                        "type": "session.update",
                        "session": {
                            "type": "realtime",
                            "instructions": self.dialogue.router_instruction(),
                            "tools": self.dialogue.router_tools(),
                        },
                    }), 2)
                    while playback.pending_bytes > 0:
                        await asyncio.sleep(0.02)
                    await asyncio.sleep(0.25)
                    mode = "listen"
                    listen_after = loop.time()
                    speech_action = None
                    route_call = None
                    continue

        async def watch_playback():
            while True:
                await asyncio.sleep(0.02)
                if playback.failed or playback.task.done():
                    raise ConnectionError("Yandex playback failed")

        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(send_input())
                group.create_task(receive_output())
                group.create_task(watch_playback())
        except BaseExceptionGroup as exc:
            if _clean_media_end(exc):
                pass
            elif _dialogue_finished(exc) is None:
                raise
        finally:
            await playback.close()
            self.last_metrics = {
                "input_pcm_bytes": input_bytes,
                "dropped_input_bytes": dropped_input_bytes,
                "output_pcm_bytes": output_bytes,
                "responses": responses,
                "route_intents": route_intents,
                "route_trace": route_trace,
                "user_transcripts": user_transcripts,
                "assistant_transcripts": assistant_transcripts,
                "assistant_texts": assistant_texts,
                "ended_outcome": self.ended_outcome,
                "opt_out": self.last_opt_out,
                "playback": playback.metrics_summary(),
            }
