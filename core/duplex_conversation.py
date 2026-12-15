"""Single staged local conversation over a duplex PCM transport.

Incoming frames remain available during model playback. Energy endpointing
is provisional and must be tuned with real calls (including acoustic echo).
No external tools, prices, CRM writes or outbound call initiation.
"""
import asyncio
import math
from collections import deque
from contextlib import aclosing
from .streaming_contracts import TELEPHONY_PCM, SpokenDelta
from .streaming_turn import stream_turn
from .pipeline_diagnostics import record_secondary_failure


class Greeting:
    async def generate(self, transcript):
        yield SpokenDelta("Добрый день! Это автоматический помощник компании Про Климат. Чем могу помочь?")


async def duplex_conversation(media, stt, llm, tts, *, max_turns=12, pause_frames=25,
                              threshold_db=-38, max_frames=1500, dialogue=None, observation=None,
                              stt_timeout_s=75, input_timeout_s=3, response_timeout_s=60, response_port=None):
    """Run on a verified media bridge. One STT turn and response at a time."""
    import numpy as np
    if response_port is not None and dialogue is not None:
        raise ValueError("response port and legacy dialogue are exclusive")
    if stt.input_format != TELEPHONY_PCM or (response_port is None and tts.output_format != TELEPHONY_PCM):
        raise ValueError("explicit telephone audio conversion required")
    if not 5 <= pause_frames <= 100 or not -70 <= threshold_db <= -10:
        raise ValueError("invalid endpointing settings")
    if not 1 <= max_turns <= 30 or not 100 <= max_frames <= 3000:
        raise ValueError("invalid turn limits")
    for timeout in (stt_timeout_s, input_timeout_s, response_timeout_s):
        if not math.isfinite(timeout) or not 0 < timeout <= 90:
            raise ValueError("invalid pipeline timeout")
    cutoff = 32768 * 10 ** (threshold_db / 20)
    prefix = deque(maxlen=10)
    speech_frames = 0
    silence_frames = 0
    turn_count = 0
    idle_frames = 0
    frames = 0
    phase = "speaking"
    input_queue = None
    stats = {"turns": 0, "barge_in": 0, "ttfa_samples_ms": [],
             "stt_queue_peak": 0, "stt_queue_depth": 0, "stt_queue_overflows": 0,
             "text_queue_peak": 0, "text_backpressure_waits": 0,
             "endpoint_count": 0, "last_endpoint": None,
             "finalizing_voiced_frames": 0, "preroll_overwritten_frames": 0, "phase": phase,
             "termination_reason": "unconfirmed", "input_frames_processed": 0,
             "cleanup_errors": []}
    if observation is not None:
        observation.update(stats)
        stats = observation

    def terminate(reason):
        # First established outcome is immutable. Cleanup and transport errors
        # are diagnostics, not substitutes for a known earlier decision.
        if stats["termination_reason"] == "unconfirmed":
            stats["termination_reason"] = reason

    def change_phase(value):
        nonlocal phase
        phase = value
        stats["phase"] = value

    def enqueue(frame):
        try:
            input_queue.put_nowait(frame)
            stats["stt_queue_depth"] = input_queue.qsize()
            stats["stt_queue_peak"] = max(stats["stt_queue_peak"], input_queue.qsize())
        except asyncio.QueueFull:
            stats["stt_queue_overflows"] += 1
            terminate("stt_input_overflow")
            raise BufferError("stt_input_overflow") from None

    endpoint_at = None
    recognition_timer = None
    if dialogue is not None:
        from .sales_dialogue import GREETING
        class SalesGreeting:
            async def generate(self, transcript):
                yield SpokenDelta(GREETING)
        greeting = SalesGreeting()
        llm = dialogue
    else:
        greeting = Greeting()

    async def respond(transcript, model):
        change_phase("speaking")
        if response_port is not None:
            async with asyncio.timeout(response_timeout_s):
                await response_port.respond(transcript, greeting=model is greeting)
            change_phase("idle")
            return
        # Separate generation from playback using a bounded text queue.
        queue = asyncio.Queue(maxsize=32)
        end = object()
        async def put_text(item):
            if queue.full():
                stats["text_backpressure_waits"] += 1
            await queue.put(item)
            stats["text_queue_peak"] = max(stats["text_queue_peak"], queue.qsize())

        async def generate():
            chars = 0
            async with aclosing(model.generate(transcript)) as source:
                async for delta in source:
                    if not isinstance(delta, SpokenDelta) or not isinstance(delta.text, str):
                        raise TypeError("invalid spoken delta")
                    chars += len(delta.text)
                    if chars > 4000:
                        raise ValueError("response exceeds staging limit")
                    await put_text(delta)
            await put_text(end)
        class BufferedLLM:
            async def generate(self, _):
                while True:
                    item = await queue.get()
                    if item is end:
                        return
                    yield item
        async with asyncio.timeout(response_timeout_s):
            async with asyncio.TaskGroup() as group:
                group.create_task(generate())
                class MeasuredSink:
                    input_format = TELEPHONY_PCM
                    first = True
                    async def write(self, pcm):
                        await media.write(pcm)
                        if self.first:
                            self.first = False
                            if observation is not None and model is not greeting and endpoint_at is not None:
                                observation["ttfa_samples_ms"].append(
                                    (asyncio.get_running_loop().time() - endpoint_at) * 1000)
                    async def flush(self):
                        await media.flush()
                await stream_turn(BufferedLLM(), tts, MeasuredSink(), transcript)
        if dialogue is not None:
            if model is greeting:
                dialogue.greeting_played()
            else:
                dialogue.on_response_played()
        change_phase("idle")

    async def recognize_and_reply(queue):
        nonlocal recognition_timer
        async def audio():
            while True:
                frame = await queue.get()
                stats["stt_queue_depth"] = queue.qsize()
                if frame is None:
                    return
                yield frame
        parts = []
        chars = 0
        timer = recognition_timer = asyncio.timeout(stt_timeout_s)
        try:
            # Bounds capture plus native finalization, even with no final STT event.
            async with timer:
                async with aclosing(audio()) as source, aclosing(stt.recognize(source)) as result:
                    async for item in result:
                        if item.final and item.text.strip():
                            chars += len(item.text) + 1
                            if chars > 4000:
                                raise ValueError("transcript exceeds staging limit")
                            parts.append(item.text.strip())
        except Exception as exc:
            # A provider's cancellation finalizer may raise ConnectionError
            # instead of CancelledError. An expired deadline is still a timeout.
            if isinstance(exc, TimeoutError) or timer.expired():
                terminate("stt_turn_timeout")
                failure = TimeoutError("stt_turn_timeout")
                if not isinstance(exc, TimeoutError):
                    record_secondary_failure(failure, "stt_deadline_teardown", exc)
                raise failure from exc
            raise
        finally:
            # Keep an expired timer visible until the timeout reason has been
            # published, including when provider teardown takes longer.
            recognition_timer = None
        if parts:
            await respond(" ".join(parts), llm)
        else:
            change_phase("idle")

    async def interrupt(task):
        # Wait for cancellation and stream_turn's flush before new generation.
        # An uncooperative provider or flush failure aborts the whole session.
        if not task.cancelling():
            task.cancel()
        done, _ = await asyncio.wait([task], timeout=3)
        if not done:
            terminate("provider_cancellation_stalled")
            # Cancellation-resistant native work cannot be forcibly killed.
            # Do not reuse the media/session; observe any eventual exception.
            task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            raise TimeoutError("response cancellation stalled")
        try:
            task.result()
        except asyncio.CancelledError:
            if dialogue is not None:
                dialogue.on_response_interrupted()

    async def receive_frame():
        timer = asyncio.timeout(input_timeout_s)
        try:
            async with timer:
                return await media.receive()
        except Exception as exc:
            if isinstance(exc, TimeoutError) or timer.expired():
                failure = TimeoutError("media_input_timeout")
                if not isinstance(exc, TimeoutError):
                    record_secondary_failure(failure, "media_deadline_teardown", exc)
                raise failure from exc
            raise

    task = asyncio.create_task(respond("greeting", greeting), name="voice-response")
    reader = None
    primary = None
    try:
        while True:
            if task is not None and task.done():
                completed, task = task, None
                completed.result()
                if phase != "idle":
                    raise RuntimeError("unexpected completed voice task")
            if phase == "idle" and (turn_count >= max_turns or ((dialogue is not None and dialogue.terminal) or (response_port is not None and response_port.terminal))):
                terminate("max_turns" if turn_count >= max_turns else "dialogue_terminal")
                break
            if reader is None:
                reader = asyncio.create_task(receive_frame(), name="voice-input")
            waiting = {reader}
            if task is not None:
                waiting.add(task)
            await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            # Observe provider failure or completion even without new input audio.
            if task is not None and task.done():
                completed, task = task, None
                completed.result()
                if phase != "idle":
                    raise RuntimeError("unexpected completed voice task")
                if turn_count >= max_turns or ((dialogue is not None and dialogue.terminal) or (response_port is not None and response_port.terminal)):
                    continue
            if not reader.done():
                continue
            completed_reader, reader = reader, None
            pcm = completed_reader.result()
            if not isinstance(pcm, bytes) or len(pcm) != 320:
                raise ValueError("expected 20 ms telephone PCM frame")
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
            voiced = float(np.sqrt(np.mean(samples**2))) >= cutoff
            stats["input_frames_processed"] += 1
            if phase == "capture":
                frames += 1
                silence_frames = 0 if voiced else silence_frames + 1
                # A reached utterance limit wins over an enqueue failure on
                # the same frame; never feed a known rejected turn to STT.
                if frames >= max_frames and silence_frames < pause_frames:
                    terminate("utterance_limit")
                    raise TimeoutError("utterance_limit")
                enqueue(pcm)
                if silence_frames >= pause_frames:
                    endpoint_at = asyncio.get_running_loop().time()
                    change_phase("finalizing")
                    stats["endpoint_count"] += 1
                    stats["last_endpoint"] = "silence"
                    stats["last_eos_frames"] = silence_frames
                    enqueue(None)
                    speech_frames = 0
                    idle_frames = 0
                    prefix.clear()
                continue
            if len(prefix) == prefix.maxlen:
                stats["preroll_overwritten_frames"] += 1
            prefix.append(pcm)
            if phase == "finalizing":
                # Never reuse STT while its native worker is finalizing.
                # Continuing speech in this window remains in bounded pre-roll.
                if voiced:
                    stats["finalizing_voiced_frames"] += 1
                speech_frames = speech_frames + 1 if voiced else 0
                continue
            idle_frames = 0 if voiced or phase == "speaking" else idle_frames + 1
            if idle_frames >= 500:
                terminate("caller_silence_timeout")
                break
            speech_frames = speech_frames + 1 if voiced else 0
            if speech_frames < 3 or turn_count >= max_turns or ((dialogue is not None and dialogue.terminal) or (response_port is not None and response_port.terminal)):
                continue
            if phase == "speaking" and task is not None:
                # Retain task ownership if terminal cancellation races with break.
                await interrupt(task)
                task = None
                stats["barge_in"] += 1
            if phase not in ("idle", "speaking"):
                raise RuntimeError("invalid voice phase")
            # Fail closed rather than silently lose unconsumed STT input.
            input_queue = asyncio.Queue(maxsize=50)
            for item in prefix:
                enqueue(item)
            frames = len(prefix)
            prefix.clear()
            silence_frames = speech_frames = idle_frames = 0
            turn_count += 1
            stats["turns"] = turn_count
            change_phase("capture")
            task = asyncio.create_task(recognize_and_reply(input_queue), name="voice-recognition")
    except asyncio.CancelledError as exc:
        primary = exc
        terminate("cancelled")
        raise
    except Exception as exc:
        primary = exc
        if (isinstance(exc, ConnectionError) and recognition_timer is not None
                and recognition_timer.expired()):
            # The STT deadline has fired, although its cancellation finalizer
            # may still be running. Do not let a faster closed transport win.
            terminate("stt_turn_timeout")
        terminate("media_input_timeout" if str(exc) == "media_input_timeout"
                  else "pipeline_timeout" if isinstance(exc, TimeoutError)
                  else getattr(exc, "media_reason", "pipeline_error"))
        # STT can establish its explicit deadline in the same scheduling
        # interval as media closure. Preserve both the exception and the reason.
        reason = stats["termination_reason"]
        if reason in ("utterance_limit", "stt_turn_timeout", "media_input_timeout") and (
                not isinstance(exc, TimeoutError) or str(exc) != reason):
            primary = TimeoutError(reason)
            record_secondary_failure(primary, "concurrent_transport_failure", exc)
            raise primary from exc
        raise
    finally:
        if reader is not None:
            reader.cancel()
            outcomes = await asyncio.gather(reader, return_exceptions=True)
            if isinstance(outcomes[0], Exception):
                stats["cleanup_errors"].append(getattr(outcomes[0], "media_reason", type(outcomes[0]).__name__))
                if primary is not None:
                    record_secondary_failure(primary, "media_reader_cleanup", outcomes[0])
        if task is not None:
            try:
                if not task.done():
                    await interrupt(task)
                else:
                    # Retrieve secondary errors even when completion raced
                    # with a primary decision; do not silently lose them.
                    outcomes = await asyncio.gather(task, return_exceptions=True)
                    if isinstance(outcomes[0], Exception):
                        raise outcomes[0]
            except Exception as cleanup:
                stats["cleanup_errors"].append(type(cleanup).__name__)
                if primary is None:
                    terminate("pipeline_cleanup_error")
                    raise
                record_secondary_failure(primary, "pipeline_cleanup", cleanup)
    result = {"turns": turn_count, "frames_in": media.frames_in, "frames_out": media.frames_out,
              "termination_reason": stats["termination_reason"], "pipeline_metrics": {
                  key: stats[key] for key in ("stt_queue_peak", "stt_queue_overflows",
                      "text_queue_peak", "text_backpressure_waits", "endpoint_count",
                      "finalizing_voiced_frames", "preroll_overwritten_frames", "barge_in", "last_endpoint")}}
    if dialogue is not None:
        result["sales"] = dialogue.summary()
    if response_port is not None:
        result["recorded"] = response_port.summary()
    return result
