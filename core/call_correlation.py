"""Offline-testable call correlation; not a production media adapter.

Register an expected UUID before originate, never bind by telephone number.
The media adapter must be verified before wiring this into a live API.
"""
import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable
from uuid import UUID


@dataclass
class PendingCall:
    session_uuid: str
    on_answer: Callable[[str], Awaitable[None]]
    on_end: Callable[[str], Awaitable[None]]
    answered: bool = False
    ended: bool = False


class CallCorrelation:
    def __init__(self):
        self._pending = None
        self._lock = asyncio.Lock()

    async def reserve(self, session_uuid, on_answer, on_end):
        session_uuid = str(UUID(session_uuid))
        async with self._lock:
            if self._pending is not None:
                raise RuntimeError("call slot occupied")
            self._pending = PendingCall(session_uuid, on_answer, on_end)

    async def answer(self, session_uuid):
        async with self._lock:
            call = self._pending
            if call is None or call.session_uuid != session_uuid or call.answered or call.ended:
                return False
            call.answered = True
        await call.on_answer(session_uuid)
        return True

    async def end(self, session_uuid, cause):
        async with self._lock:
            call = self._pending
            if call is None or call.session_uuid != session_uuid or call.ended:
                return False
            call.ended = True
        await call.on_end(cause)
        return True

    async def release(self, session_uuid):
        async with self._lock:
            call = self._pending
            if call is None or call.session_uuid != session_uuid or not call.ended:
                return False
            self._pending = None
            return True
