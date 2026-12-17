"""Yandex Realtime audio-in/audio-out staging profile.

Protocol: official /v1/realtime/openai session.update, server VAD and
response.output_audio.delta. No separate text/TTS request or tool execution.
A fresh, confirmed 8 kHz session is required before accepting telephone audio.
"""
import asyncio
import base64
import json
import re
from contextlib import asynccontextmanager
from urllib.parse import urlencode

import aiohttp

from .audio_playback import AudioPlayback
from .streaming_contracts import TELEPHONY_PCM
from .provider_contract import YANDEX, ProviderFailure, provider_boundary
from .secret_config import require_secret


DEFAULT_INSTRUCTIONS = (
    "Ты автоматический голосовой помощник компании Про Климат. "
    "Начни с короткого приветствия, говори по-русски естественно. "
    "Один вопрос за раз. Уточняй потребность клиента. "
    "Это испытание: не называй неподтверждённые цены, скидки, наличие, "
    "не принимай заказы, не обещай звонок. Не произноси служебные теги."
)

END_CALL_TOOL = {
    "type": "function",
    "name": "end_call",
    "description": "Завершить телефонный звонок после финальной фразы сценария.",
    "parameters": {
        "type": "object",
        "properties": {"outcome": {"type": "string"}},
        "required": ["outcome"],
        "additionalProperties": False,
    },
}


class EndCallRequested(Exception):
    """Internal signal: the model finished the scenario and asked to hang up."""

    def __init__(self, outcome):
        self.outcome = outcome
        super().__init__(outcome)


class YandexDuplex:
    input_format = output_format = TELEPHONY_PCM
    capabilities = YANDEX

    def __init__(self, folder, key, model, voice, instructions=None, *,
                 echo_guard=False, end_call_tool=False, tools=None,
                 vad_silence_ms=400, speed=1.0):
        if not isinstance(folder, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", folder):
            raise ValueError("explicit Yandex folder required")
        try:
            require_secret("YC_REALTIME_API_KEY", key or "")
        except RuntimeError:
            raise ProviderFailure("yandex", "missing_key") from None
        if not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)?", model):
            raise ValueError("explicit model identifier required")
        if not isinstance(voice, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", voice):
            raise ValueError("explicit compatible voice required")
        if instructions is not None and (
            not isinstance(instructions, str) or not instructions.strip()
            or len(instructions) > 64_000
        ):
            raise ValueError("instructions must be 1-64000 characters")
        if type(vad_silence_ms) is not int or not 100 <= vad_silence_ms <= 2000:
            raise ValueError("vad_silence_ms must be 100-2000")
        if (isinstance(speed, bool) or not isinstance(speed, (int, float))
                or not 0.5 <= speed <= 2.0):
            raise ValueError("speed must be 0.5-2.0")
        self.url = "wss://ai.api.cloud.yandex.net/v1/realtime/openai?" + urlencode({
            "model": f"gpt://{folder}/{model}"})
        self._key = key
        self.model = model
        self.voice = voice
        self.instructions = instructions
        self.echo_guard = echo_guard
        self.end_call_tool = end_call_tool
        self.tools = tools
        self.vad_silence_ms = vad_silence_ms
        self.speed = float(speed)
        self.ended_outcome = None

    def credentials_ready(self):
        try:
            require_secret("YC_REALTIME_API_KEY", self._key)
            return True
        except RuntimeError:
            return False

    def config(self):
        session = {
            "type": "realtime",
            "instructions": self.instructions or DEFAULT_INSTRUCTIONS,
            "output_modalities": ["audio"],
            "audio": {
                "input": {"format": {"type": "audio/pcm", "rate": 8000},
                          "languages": ["ru-RU"],
                          "turn_detection": {"type": "server_vad",
                                             "threshold": 0.5,
                                             "silence_duration_ms": self.vad_silence_ms}},
                "output": {"format": {"type": "audio/pcm", "rate": 8000},
                           "voice": self.voice, "speed": self.speed},
            },
            "max_output_tokens": 160,
            "tools": (list(self.tools) if self.tools is not None
                      else ([END_CALL_TOOL] if self.end_call_tool else [])),
        }
        if self.model.split("/")[0] == "speech-realtime-max-tts-live":
            session["reasoning"] = {"effort": "none"}
        return {"type": "session.update", "session": session}

    @staticmethod
    async def event(ws):
        msg = await ws.receive()
        if msg.type != aiohttp.WSMsgType.TEXT:
            raise ProviderFailure("yandex", "provider_transport_lost")
        try:
            event = json.loads(msg.data)
        except (ValueError, TypeError):
            raise ValueError('invalid Yandex event format') from None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise ValueError("invalid Yandex event")
        if event["type"] == "error":
            # Never include raw provider messages, which may contain secrets or speech.
            error = event.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            if not isinstance(code, str):
                code = None
            reason = {"rate_limit_exceeded": "quota_exhausted", "insufficient_quota": "quota_exhausted",
                      "invalid_api_key": "authentication", "permission_denied": "authentication"}.get(code, "provider_error")
            raise ProviderFailure("yandex", reason, message="Yandex realtime error")
        return event

    async def configure(self, ws):
        await ws.send_json(self.config())
        async with asyncio.timeout(10):
            while True:
                event = await self.event(ws)
                if event["type"] == "session.updated":
                    session = event["session"]
                    audio = session.get("audio")
                    if not isinstance(audio, dict):
                        raise ValueError("Yandex did not confirm telephone PCM format")
                    for direction in ("input", "output"):
                        part = audio.get(direction)
                        fmt = part.get("format") if isinstance(part, dict) else None
                        if not isinstance(fmt, dict) or fmt.get("type") != "audio/pcm":
                            raise ValueError("Yandex did not confirm telephone PCM format")
                        # Yandex applies the requested 8 kHz rate but currently
                        # reports rate=null in session.updated. An explicit
                        # non-telephone rate is still rejected.
                        rate = fmt.get("rate")
                        if rate is not None and rate != 8000:
                            raise ValueError("Yandex did not confirm telephone PCM format")
                    modalities = session.get("output_modalities")
                    if not isinstance(modalities, list) or "audio" not in modalities:
                        raise ValueError("Yandex did not confirm audio output")
                    # Yandex sends an initial session.updated with the default
                    # voice before the update with the requested voice.
                    # Do not start audio on the default configuration.
                    output = audio.get("output")
                    voice = output.get("voice") if isinstance(output, dict) else None
                    if isinstance(voice, str) and voice.lower() != self.voice.lower():
                        continue
                    return

    @asynccontextmanager
    async def connect(self):
        timeout = aiohttp.ClientTimeout(total=None, connect=10, sock_connect=10)
        with provider_boundary("yandex"):
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False,
                                             headers={"Authorization": "Api-Key " + self._key}) as http:
                async with http.ws_connect(self.url, heartbeat=20, max_msg_size=1024*1024) as ws:
                    await self.configure(ws)
                    yield ws

    async def converse(self, ws, media):
        """One session; provider VAD interrupts audio, not inbound capture."""
        # A single LiveTTS response can be much longer than the 8 s that fit
        # into 128 KB of 8 kHz PCM; the provider streams it faster than
        # real-time playback, so keep enough headroom for a full reply.
        playback = AudioPlayback(media.write, max_bytes=512000, timeout=2)
        playback.start()
        self.ended_outcome = None
        active_id = None
        interrupted = 0
        responses = 0
        input_bytes = 0
        output_bytes = 0
        discard_bytes = 0
        dropped_input_bytes = 0
        user_transcripts = 0
        assistant_transcripts = 0
        tail = b""
        end_outcome = None
        ending = False
        last_busy = 0.0

        def clean_media_end(exc):
            if isinstance(exc, BaseExceptionGroup):
                return all(clean_media_end(item) for item in exc.exceptions)
            return getattr(exc, "media_reason", None) == "media_closed"

        def find_end_call(exc):
            if isinstance(exc, BaseExceptionGroup):
                for item in exc.exceptions:
                    found = find_end_call(item)
                    if found is not None:
                        return found
                return None
            return exc if isinstance(exc, EndCallRequested) else None

        async def send_input():
            nonlocal input_bytes, dropped_input_bytes, last_busy, ending
            loop = asyncio.get_running_loop()
            while True:
                pcm = await media.receive()
                if not isinstance(pcm, bytes) or len(pcm) != 320:
                    raise ValueError("invalid telephone PCM frame")
                if ending:
                    dropped_input_bytes += len(pcm)
                    continue
                if self.echo_guard:
                    now = loop.time()
                    busy = active_id is not None or playback.pending_bytes > 0
                    if busy:
                        last_busy = now
                    if busy:
                        dropped_input_bytes += len(pcm)
                        continue
                    # Acoustic echo often outlives the last played frame.
                    if now < last_busy + 0.25:
                        dropped_input_bytes += len(pcm)
                        continue
                await asyncio.wait_for(ws.send_json({
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(pcm).decode("ascii"),
                }), 2)
                input_bytes += len(pcm)

        async def clear():
            nonlocal active_id, interrupted, tail
            active_id = None
            tail = b""
            await playback.interrupt()
            if playback.failed:
                raise ConnectionError("Yandex playback failed")
            await asyncio.wait_for(media.flush(), 2)
            interrupted += 1

        async def receive_output():
            nonlocal active_id, responses, output_bytes, discard_bytes, tail
            nonlocal end_outcome, ending, user_transcripts, assistant_transcripts
            while True:
                event = await self.event(ws)
                kind = event["type"]
                if kind == "input_audio_buffer.speech_started":
                    # Server VAD owns response cancellation. Do not send an
                    # additional cancel for a response it has already cancelled.
                    if active_id is not None or playback.pending_bytes:
                        await clear()
                elif kind == "response.created":
                    identifier = event.get("response", {}).get("id")
                    if not isinstance(identifier, str) or not identifier or active_id is not None:
                        raise ValueError("invalid or overlapping realtime response")
                    active_id = identifier
                    tail = b""
                    responses += 1
                elif kind == "response.output_audio.delta":
                    encoded = event.get("delta")
                    if not isinstance(encoded, str) or len(encoded) > 262144:
                        raise ValueError("invalid Yandex audio delta")
                    raw = base64.b64decode(encoded, validate=True)
                    if active_id is None or event.get("response_id") != active_id:
                        discard_bytes += len(raw)
                        continue
                    data = tail + raw
                    size = len(data) - len(data) % 320
                    for offset in range(0, size, 320):
                        playback.submit(data[offset:offset+320])
                    tail = data[size:]
                    output_bytes += len(raw)
                elif kind == "response.done":
                    response = event.get("response", {})
                    if response.get("status") in ("failed", "incomplete"):
                        raise ConnectionError("Yandex response did not complete")
                    if active_id is not None and response.get("id") == active_id:
                        if response.get("status") == "cancelled":
                            await clear()
                        elif response.get("status") == "completed":
                            if len(tail) % 2:
                                raise ValueError("truncated Yandex PCM sample")
                            if tail:
                                playback.submit(tail)
                            tail = b""
                            active_id = None
                            if end_outcome is not None:
                                while playback.pending_bytes > 0:
                                    await asyncio.sleep(0.02)
                                await asyncio.sleep(0.25)
                                raise EndCallRequested(end_outcome)
                        else:
                            raise ValueError("unknown Yandex terminal status")
                elif kind == "conversation.item.input_audio_transcription.completed":
                    if isinstance(event.get("transcript"), str):
                        user_transcripts += 1
                elif kind == "response.output_audio_transcript.done":
                    if isinstance(event.get("transcript"), str):
                        assistant_transcripts += 1
                elif kind == "response.function_call_arguments.done":
                    if not self.end_call_tool or event.get("name") != "end_call":
                        raise ValueError("tools are not enabled in staging")
                    try:
                        arguments = json.loads(event.get("arguments") or "{}")
                    except (TypeError, ValueError):
                        raise ValueError("invalid end_call arguments") from None
                    outcome = arguments.get("outcome") if isinstance(arguments, dict) else None
                    if not isinstance(outcome, str) or not outcome.strip() or len(outcome) > 64:
                        raise ValueError("invalid end_call outcome")
                    end_outcome = outcome.strip()
                    ending = True
                elif kind == "response.function_call_arguments.delta":
                    if not self.end_call_tool:
                        raise ValueError("tools are not enabled in staging")
                    # The complete arguments arrive in ...arguments.done.
                elif kind.startswith("response.mcp_call"):
                    raise ValueError("tools are not enabled in staging")
                elif kind == "response.output_item.done":
                    item = event.get("item", {})
                    if item.get("type") in ("function_call", "mcp_call"):
                        if not (self.end_call_tool and item.get("type") == "function_call"
                                and item.get("name") == "end_call"):
                            raise ValueError("tools are not enabled in staging")

        async def watch_playback():
            while True:
                await asyncio.sleep(.02)
                if playback.failed or playback.task.done():
                    raise ConnectionError("Yandex playback failed")

        try:
            # Request initial greeting; then server VAD handles following turns.
            await asyncio.wait_for(ws.send_json({"type": "response.create"}), 2)
            async with asyncio.TaskGroup() as group:
                group.create_task(send_input())
                group.create_task(receive_output())
                group.create_task(watch_playback())
        except EndCallRequested as exc:
            self.ended_outcome = exc.outcome
        except BaseExceptionGroup as exc:
            # A normal telephone hangup closes the media WebSocket without a
            # transport failure. The handler still gets the ESL terminal event
            # and releases the reservation; keep this path quiet.
            if clean_media_end(exc):
                pass
            else:
                end_request = find_end_call(exc)
                if end_request is None:
                    raise
                self.ended_outcome = end_request.outcome
        finally:
            await playback.close()
            # Close paths in the caller stop the media bridge; an actual
            # terminal ESL event is needed to release the durable reservation.
            self.last_metrics = {
                "input_pcm_bytes": input_bytes, "output_pcm_bytes": output_bytes,
                "discarded_provider_bytes": discard_bytes, "responses": responses,
                "interruptions": interrupted, "echo_guard_dropped_bytes": dropped_input_bytes,
                "user_transcripts": user_transcripts,
                "assistant_transcripts": assistant_transcripts,
                "ended_outcome": self.ended_outcome,
                "playback": playback.metrics_summary(),
            }
