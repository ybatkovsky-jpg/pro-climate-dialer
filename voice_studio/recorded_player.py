"""Offline recorded playback over MediaSink, never through TTS.

A sink must honor cancellation of write and acknowledge actual queue discard
in flush. A stalled transport is poisoned, never reused.
"""
import asyncio
from dataclasses import dataclass
from hashlib import sha256
import math
from core.streaming_contracts import TELEPHONY_PCM
from .runtime_router import validate_pin, Asset

class PlaybackError(RuntimeError):
    pass

@dataclass(frozen=True)
class Clip:
    asset:Asset
    size:int
    duration_ms:int
    data:bytes

@dataclass(frozen=True)
class PlaybackResult:
    status:str
    frames:int

class RecordedResponsePlayer:
    def __init__(self, sink, graph, manifest, session, load, *, timeout=3):
        if sink.input_format != TELEPHONY_PCM:
            raise ValueError("telephone PCM required")
        if type(timeout) not in (int,float) or not math.isfinite(timeout) or not 0<timeout<=10:
            raise ValueError("invalid playback timeout")
        self._assets=validate_pin(graph,manifest,session)
        self._sink=sink
        self._load=load
        self._timeout=timeout
        self._task=None
        self._writer=None
        self._generation=0
        self._closed=False
        self._stopping=False
        self._lock=asyncio.Lock()

    @property
    def closed(self):
        return self._closed

    def _clip(self,utterance_id,asset):
        expected=self._assets.get(utterance_id)
        if expected is None or asset!=expected:
            raise PlaybackError("missing_clip")
        try:
            c=self._load(expected)
        except FileNotFoundError as exc:
            raise PlaybackError("missing_clip") from exc
        except PlaybackError:
            raise
        except Exception as exc:
            raise PlaybackError("changed_clip") from exc
        if not isinstance(c,Clip) or c.asset!=expected or type(c.data) is not bytes:
            raise PlaybackError("changed_clip")
        if (type(c.size) is not int or type(c.duration_ms) is not int
            or not 0<c.size<=960000 or c.size%2 or len(c.data)!=c.size
            or c.duration_ms!=c.size*1000//16000
            or sha256(c.data).hexdigest()!=expected.sha256):
            raise PlaybackError("changed_clip")
        return c

    async def _produce(self,clip,generation):
        frames=0
        for offset in range(0,clip.size,320):
            if self._closed or self._generation!=generation:
                raise asyncio.CancelledError
            # The deadline waits on a child without cancelling the producer.
            # Only the producer owns cancellation of this write.
            writer=self._writer=asyncio.create_task(self._sink.write(clip.data[offset:offset+320]))
            try:
                done,_=await asyncio.wait({writer},timeout=2*self._timeout)
                if not done:
                    raise PlaybackError("write_timeout")
                writer.result()
            except BaseException:
                if not writer.done():
                    writer.cancel()
                    done,_=await asyncio.wait({writer},timeout=self._timeout)
                    if not done:
                        self._closed=True
                        writer.add_done_callback(self._observe)
                        raise PlaybackError("playback_cancellation_stalled")
                    if not writer.cancelled():
                        self._observe(writer)
                        self._closed=True
                        raise PlaybackError("playback_cancellation_stalled")
                raise
            finally:
                if writer.done():
                    self._writer=None
            if self._closed or self._generation!=generation:
                raise PlaybackError("playback_cancellation_stalled")
            frames+=1
        return PlaybackResult("delivered",frames)

    @staticmethod
    def _observe(task):
        if not task.cancelled():
            task.exception()

    async def _flush(self):
        # Bound even cancellation-resistant flush implementations.
        task=asyncio.create_task(self._sink.flush())
        try:
            done,_=await asyncio.wait({task},timeout=self._timeout)
            if not done:
                raise PlaybackError("flush_timeout")
            task.result()
        except BaseException:
            self._closed=True
            if not task.done():
                task.cancel()
                task.add_done_callback(self._observe)
            raise

    async def _stop(self, *, close=False):
        async with self._lock:
            if close:self._closed=True
            task=self._task
            if task is None:return
            self._stopping=True
            self._generation+=1
            try:
                if not task.done():
                    task.cancel()
                    done,_=await asyncio.wait({task},timeout=2*self._timeout)
                    if not done:
                        self._closed=True
                        task.add_done_callback(self._observe)
                        raise PlaybackError("playback_cancellation_stalled")
                    if not task.cancelled():
                        self._closed=True
                        self._observe(task)
                        if self._writer is None or self._writer.done():
                            await self._flush()
                        raise PlaybackError("playback_cancellation_stalled")
                if not task.cancelled() and task.exception() is not None:
                    self._closed=True
                await self._flush()
            except BaseException:
                self._closed=True
                raise
            finally:
                self._task=None
                self._stopping=False

    async def play(self,utterance_id,asset):
        # No await between ownership check and task creation.
        if self._closed:raise PlaybackError("player_closed")
        if self._task is not None or self._stopping:raise PlaybackError("playback_busy")
        try:
            clip=self._clip(utterance_id,asset)
        except PlaybackError:
            self._closed=True
            raise
        generation=self._generation
        task=self._task=asyncio.create_task(self._produce(clip,generation))
        try:
            result=await asyncio.shield(task)
            if generation!=self._generation or self._closed:
                return PlaybackResult("interrupted",0)
            return result
        except asyncio.CancelledError:
            if generation!=self._generation:
                return PlaybackResult("interrupted",0)
            # External cancellation owns cleanup; never leave a producer.
            await self._stop(close=False)
            raise
        except Exception as exc:
            if generation!=self._generation:
                return PlaybackResult("interrupted",0)
            self._closed=True
            await self._stop(close=True)
            raise PlaybackError("sink_error") from exc
        finally:
            if self._task is task and not self._stopping:
                self._task=None

    async def barge_in(self):
        await self._stop()

    async def disconnect(self):
        await self._stop(close=True)
