"""Single staged local conversation over a duplex PCM transport.

Incoming frames remain available during model playback. Energy endpointing
is provisional and must be tuned with real calls (including acoustic echo).
No external tools, prices, CRM writes or outbound call initiation.
"""
import asyncio
from collections import deque
from contextlib import aclosing
from .streaming_contracts import TELEPHONY_PCM, SpokenDelta
from .streaming_turn import stream_turn


class Greeting:
    async def generate(self, transcript):
        yield SpokenDelta("Добрый день! Это автоматический помощник компании Про Климат. Чем могу помочь?")


async def duplex_conversation(media, stt, llm, tts, *, max_turns=12, pause_frames=25,
                              threshold_db=-38, max_frames=1500, dialogue=None, observation=None):
    """Run on a verified media bridge. One STT turn and response at a time."""
    import numpy as np
    if stt.input_format != TELEPHONY_PCM or tts.output_format != TELEPHONY_PCM:
        raise ValueError("explicit telephone audio conversion required")
    if not 5 <= pause_frames <= 100 or not -70 <= threshold_db <= -10:
        raise ValueError("invalid endpointing settings")
    if not 1 <= max_turns <= 30 or not 100 <= max_frames <= 3000:
        raise ValueError("invalid turn limits")
    cutoff = 32768 * 10 ** (threshold_db / 20)
    prefix = deque(maxlen=10)
    speech_frames = 0
    silence_frames = 0
    turn_count = 0
    idle_frames = 0
    frames = 0
    phase = "speaking"
    input_queue = None
    if observation is not None:
        observation.update(turns=0, barge_in=0, ttfa_samples_ms=[])
    endpoint_at = None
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
        nonlocal phase
        phase = "speaking"
        # Separate generation from playback using a bounded text queue.
        queue = asyncio.Queue(maxsize=32)
        end = object()
        async def generate():
            chars = 0
            async with aclosing(model.generate(transcript)) as source:
                async for delta in source:
                    if not isinstance(delta, SpokenDelta) or not isinstance(delta.text, str):
                        raise TypeError("invalid spoken delta")
                    chars += len(delta.text)
                    if chars > 4000:
                        raise ValueError("response exceeds staging limit")
                    await queue.put(delta)
            await queue.put(end)
        class BufferedLLM:
            async def generate(self, _):
                while True:
                    item = await queue.get()
                    if item is end:
                        return
                    yield item
        async with asyncio.timeout(60):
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
        phase = "idle"

    async def recognize_and_reply(queue):
        nonlocal phase
        async def audio():
            while True:
                frame = await queue.get()
                if frame is None:
                    return
                yield frame
        parts = []
        chars = 0
        async with aclosing(audio()) as source, aclosing(stt.recognize(source)) as result:
            async for item in result:
                if item.final and item.text.strip():
                    chars += len(item.text) + 1
                    if chars > 4000:
                        raise ValueError("transcript exceeds staging limit")
                    parts.append(item.text.strip())
        if parts:
            await respond(" ".join(parts), llm)
        else:
            phase = "idle"

    async def interrupt(task):
        # Wait for cancellation and stream_turn's flush before new generation.
        # An uncooperative provider or flush failure aborts the whole session.
        task.cancel()
        done, _ = await asyncio.wait([task], timeout=3)
        if not done:
            raise TimeoutError("response cancellation stalled")
        try:
            task.result()
        except asyncio.CancelledError:
            if dialogue is not None:
                dialogue.on_response_interrupted()

    task = asyncio.create_task(respond("greeting", greeting))
    try:
        while turn_count < max_turns or phase != "idle":
            if task is not None and task.done():
                task.result()
                task = None
                if phase != "idle":
                    raise RuntimeError("unexpected completed voice task")
            if phase == "idle" and (turn_count >= max_turns or (dialogue is not None and dialogue.terminal)):
                break
            pcm = await media.receive()
            if len(pcm) != 320:
                raise ValueError("expected 20 ms telephone PCM frame")
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
            voiced = float(np.sqrt(np.mean(samples**2))) >= cutoff
            prefix.append(pcm)
            if phase == "capture":
                input_queue.put_nowait(pcm)
                frames += 1
                silence_frames = 0 if voiced else silence_frames + 1
                if silence_frames >= pause_frames or frames >= max_frames:
                    endpoint_at = asyncio.get_running_loop().time()
                    phase = "finalizing"
                    input_queue.put_nowait(None)
                    speech_frames = 0
                    idle_frames = 0
                continue
            if phase == "finalizing":
                # Never reuse STT while its native worker is finalizing.
                # Continuing speech in this window remains in the pre-roll.
                speech_frames = speech_frames + 1 if voiced else 0
                continue
            idle_frames = 0 if voiced or phase == "speaking" else idle_frames + 1
            if idle_frames >= 500:
                break
            speech_frames = speech_frames + 1 if voiced else 0
            if speech_frames < 3 or turn_count >= max_turns or (dialogue is not None and dialogue.terminal):
                continue
            if phase == "speaking" and task is not None:
                await interrupt(task)
                if observation is not None:
                    observation["barge_in"] += 1
                task = None
            if phase not in ("idle", "speaking"):
                raise RuntimeError("invalid voice phase")
            # At most one second of unconsumed STT input, fail rather than
            # silently lose speech or build multi-second latency.
            input_queue = asyncio.Queue(maxsize=50)
            for item in prefix:
                input_queue.put_nowait(item)
            frames = len(prefix)
            silence_frames = speech_frames = idle_frames = 0
            turn_count += 1
            if observation is not None:
                observation["turns"] = turn_count
            phase = "capture"
            task = asyncio.create_task(recognize_and_reply(input_queue))
    finally:
        if task is not None and not task.done():
            await interrupt(task)
    result = {"turns": turn_count, "frames_in": media.frames_in, "frames_out": media.frames_out}
    if dialogue is not None:
        result["sales"] = dialogue.summary()
    return result
