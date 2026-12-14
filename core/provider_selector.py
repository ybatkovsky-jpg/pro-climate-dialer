"""Fail-closed, pre-call provider selection. No network or telephony effects.

A profile is an immutable combination of provider/model/config revision.
An operator-approved profile still needs fresh runtime readiness evidence.
This module is a staging policy, not a balance checker or a live dialer.
"""
from dataclasses import dataclass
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


class NoReadyProfile(RuntimeError):
    pass


class ProviderSelector:
    """One reserved profile per session, in explicit primary/backup order."""

    def __init__(self, profiles, *, max_age_s=30.0, clock=time.monotonic):
        self.profiles = tuple(profiles)
        if not self.profiles or len({p.profile_id for p in self.profiles}) != len(self.profiles):
            raise ValueError("profiles must have unique identifiers")
        if any(not p.profile_id or not p.revision for p in self.profiles):
            raise ValueError("profile identity and revision required")
        if not math.isfinite(max_age_s) or not 0 < max_age_s <= 300:
            raise ValueError("invalid readiness lifetime")
        self.max_age_s = max_age_s
        self.clock = clock
        self._active = None
        self._blocked = set()

    def reserve(self, session_id, readiness):
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("session identity required")
        if self._active is not None:
            raise RuntimeError("previous session not reconciled")
        now = self.clock()
        if not math.isfinite(now):
            raise NoReadyProfile("invalid readiness clock")
        records = tuple(readiness)
        for profile in self.profiles:
            if profile.approved is not True or profile.profile_id in self._blocked:
                continue
            matching = [r for r in records if r.profile_id == profile.profile_id]
            # Conflicting snapshots are not trustworthy.
            if len(matching) != 1:
                continue
            item = matching[0]
            if item.revision != profile.revision or not math.isfinite(item.checked_at):
                continue
            if not 0 <= now - item.checked_at <= self.max_age_s:
                continue
            if not all(flag is True for flag in (
                item.stt_ready, item.llm_ready, item.tts_ready,
                item.media_ready, item.budget_ready,
            )):
                continue
            self._active = (session_id, profile)
            return profile
        raise NoReadyProfile("no approved healthy voice profile")

    def mark_failure(self, session_id):
        """Quarantine failed profile, but retain session reservation."""
        if self._active is None or self._active[0] != session_id:
            raise RuntimeError("unknown active session")
        self._blocked.add(self._active[1].profile_id)

    def release(self, session_id, *, terminal_confirmed):
        """Uncertain originate/hangup must not free the slot."""
        if self._active is None or self._active[0] != session_id:
            raise RuntimeError("unknown active session")
        if terminal_confirmed is not True:
            raise RuntimeError("terminal state not confirmed")
        self._active = None

    def clear_quarantine(self, profile_id, *, operator_confirmed):
        if self._active is not None or operator_confirmed is not True:
            raise RuntimeError("operator reconciliation required")
        self._blocked.discard(profile_id)
