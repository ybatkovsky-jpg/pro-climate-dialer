"""Fail-closed, pre-call provider selection. No network or telephony effects.

A profile is an immutable combination of provider/model/config revision.
An operator-approved profile still needs fresh runtime readiness evidence.
This module is a staging policy, not a balance checker or a live dialer.
"""
from dataclasses import dataclass
from contextlib import contextmanager
from threading import RLock
from .provider_state_store import SelectionState
import math
import time


@dataclass(frozen=True)
class VoiceProfile:
    profile_id: str
    revision: str
    approved: bool = False


@dataclass(frozen=True)
class Readiness:
    profile_id: str
    revision: str
    checked_at: float  # monotonic clock, process-local; never persist
    stt_ready: bool = False
    llm_ready: bool = False
    tts_ready: bool = False
    media_ready: bool = False
    budget_ready: bool = False
    failure_reason: str | None = None


class NoReadyProfile(RuntimeError):
    pass


class ProviderSelector:
    """One reserved profile per session, in explicit primary/backup order."""

    def __init__(self, profiles, *, max_age_s=30.0, clock=time.monotonic, store=None):
        self.profiles = tuple(profiles)
        if not self.profiles or len({p.profile_id for p in self.profiles}) != len(self.profiles):
            raise ValueError("profiles must have unique identifiers")
        if any(not p.profile_id or not p.revision for p in self.profiles):
            raise ValueError("profile identity and revision required")
        if not math.isfinite(max_age_s) or not 0 < max_age_s <= 300:
            raise ValueError("invalid readiness lifetime")
        self.max_age_s = max_age_s
        self.clock = clock
        self.store = store
        self._memory = SelectionState()
        self._lock = RLock()

    @contextmanager
    def _transaction(self):
        with self._lock:
            if self.store is not None:
                with self.store.transaction() as state:
                    yield state
            else:
                yield self._memory

    def reserve(self, session_id, readiness):
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("session identity required")
        records = tuple(readiness)
        with self._transaction() as state:
            if state.active is not None:
                raise RuntimeError("previous session not reconciled")
            now = self.clock()
            if not math.isfinite(now):
                raise NoReadyProfile("invalid readiness clock")
            for profile in self.profiles:
                if profile.approved is not True or profile.profile_id in state.blocked:
                    continue
                matching = [r for r in records if r.profile_id == profile.profile_id]
                if len(matching) != 1:
                    continue
                item = matching[0]
                if item.revision != profile.revision or not math.isfinite(item.checked_at):
                    continue
                if not 0 <= now - item.checked_at <= self.max_age_s:
                    continue
                # A confirmed quota/auth rejection is not mere lack of readiness.
                if item.failure_reason in ('quota_exhausted', 'authentication', 'missing_key'):
                    from .provider_contract import ProviderFailure
                    raise ProviderFailure(profile.profile_id, item.failure_reason)
                if not all(flag is True for flag in (
                    item.stt_ready, item.llm_ready, item.tts_ready,
                    item.media_ready, item.budget_ready,
                )):
                    continue
                state.active = (session_id, profile.profile_id, profile.revision)
                # The context manager commits before the caller can originate.
                return profile
            raise NoReadyProfile("no approved healthy voice profile")

    def mark_failure(self, session_id):
        """Quarantine failed profile, but retain session reservation."""
        with self._transaction() as state:
            if state.active is None or state.active[0] != session_id:
                raise RuntimeError("unknown active session")
            state.blocked.add(state.active[1])

    def release(self, session_id, *, terminal_confirmed):
        """Uncertain originate/hangup must not free the slot."""
        with self._transaction() as state:
            if state.active is None or state.active[0] != session_id:
                raise RuntimeError("unknown active session")
            if terminal_confirmed is not True:
                raise RuntimeError("terminal state not confirmed")
            state.active = None

    def clear_quarantine(self, profile_id, *, operator_confirmed):
        with self._transaction() as state:
            if state.active is not None or operator_confirmed is not True:
                raise RuntimeError("operator reconciliation required")
            state.blocked.discard(profile_id)
