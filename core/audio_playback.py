"""Bounded asynchronous PCM playback. No telephony-specific assumptions."""
import asyncio
import time
from .latency_metrics import LatencySamples


class PlaybackOverflow(RuntimeError):
    pass


class AudioPlayback:
    def __init__(self, sink, max_bytes=64000, timeout=5.0):
        self.sink = sink
        self.max_bytes = max_bytes
        self.timeout = timeout
        self.queue = asyncio.Queue()
        self.pending_bytes = 0
        self.peak_bytes = 0
        self.max_wait_ms = 0.0
        self.delivered_bytes = 0
        self.overflows = 0
        self.task = None
        self.failed = False
        self.interruptions = 0
        self._active = None
        self._interrupting = False
        self._cancelled_frame = None
        self._interrupt_lock = asyncio.Lock()
        self.discarded_bytes = 0
        self.queue_wait = LatencySamples()
        self.sink_duration = LatencySamples()
        self.interrupt_duration = LatencySamples()

    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self._run())

    def submit(self, pcm):
        if self.failed or self.task is None or self.task.done():
            raise PlaybackOverflow("playback_unavailable")
        if not isinstance(pcm, bytes) or len(pcm) % 2:
            raise ValueError("invalid PCM16")
        if not pcm:
            return
        if self._interrupting:
            self.discarded_bytes += len(pcm)
            return
        if self.pending_bytes + len(pcm) > self.max_bytes:
            self.overflows += 1
            raise PlaybackOverflow("playback_buffer_full")
        self.pending_bytes += len(pcm)
        self.peak_bytes = max(self.peak_bytes, self.pending_bytes)
        self.queue.put_nowait((time.monotonic(), pcm))

    async def _run(self):
        try:
            while True:
                queued, pcm = await self.queue.get()
                try:
                    started = time.monotonic()
                    wait_ms = (started - queued) * 1000
                    self.queue_wait.add(wait_ms)
                    self.max_wait_ms = max(self.max_wait_ms, wait_ms)
                    self._active = asyncio.create_task(self.sink(pcm))
                    try:
                        await asyncio.wait_for(self._active, self.timeout)
                        self.delivered_bytes += len(pcm)
                        self.sink_duration.add((time.monotonic() - started) * 1000)
                    except asyncio.CancelledError:
                        if self._cancelled_frame is not self._active or asyncio.current_task().cancelling():
                            raise
                        self.discarded_bytes += len(pcm)
                    finally:
                        self._cancelled_frame = None
                        self._active = None
                finally:
                    self.pending_bytes -= len(pcm)
                    self.queue.task_done()
        except asyncio.CancelledError:
            raise
        except Exception:
            self.failed = True
        finally:
            self.clear()

    def clear(self):
        while not self.queue.empty():
            _, pcm = self.queue.get_nowait()
            self.pending_bytes -= len(pcm)
            self.discarded_bytes += len(pcm)
            self.queue.task_done()

    async def interrupt(self):
        """Cancel the cooperative sink and discard pending frames."""
        started = time.monotonic()
        async with self._interrupt_lock:
            self.interruptions += 1
            self._interrupting = True
            try:
                self.clear()
                active = self._active
                if active is not None:
                    self._cancelled_frame = active
                    active.cancel()
                    await asyncio.gather(active, return_exceptions=True)
                self.clear()
            finally:
                self._interrupting = False
                self.interrupt_duration.add((time.monotonic() - started) * 1000)

    def metrics_summary(self):
        return {
            'queue_wait': self.queue_wait.summary(),
            'sink_duration': self.sink_duration.summary(),
            'interrupt_duration': self.interrupt_duration.summary(),
            'peak_pending_bytes': self.peak_bytes,
            'completed_frame_bytes': self.delivered_bytes,
            'discarded_frame_bytes': self.discarded_bytes,
            'overflows': self.overflows,
            'failed': self.failed,
        }

    async def close(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self.clear()
