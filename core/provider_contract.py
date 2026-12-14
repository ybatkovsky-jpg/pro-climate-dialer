"""Declared adapter capabilities and fail-closed provider errors.

Limits are local safety limits, not vendor service guarantees.
"""
from dataclasses import dataclass
from contextlib import contextmanager
from typing import Protocol
from .voice_budget import BudgetExceeded
import aiohttp
from .streaming_contracts import PCMFormat, TELEPHONY_PCM


class ProviderFailure(ConnectionError):
    def __init__(self, provider, reason, *, status=None, message=None):
        self.provider, self.reason, self.status = provider, reason, status
        super().__init__(message or reason)


def http_failure(provider, status, prefix):
    reason = ("authentication" if status in (401, 403) else
              "quota_exhausted" if status == 429 else
              "provider_unavailable" if 500 <= status <= 599 else "request_rejected")
    return ProviderFailure(provider, reason, status=status, message=f"{prefix}_http_{status}")


@contextmanager
def provider_boundary(provider):
    try:
        yield
    except ProviderFailure:
        raise
    except aiohttp.ClientResponseError as exc:
        raise http_failure(provider, exc.status, provider) from None
    except TimeoutError:
        raise ProviderFailure(provider, "provider_timeout") from None
    except aiohttp.ClientError:
        raise ProviderFailure(provider, "provider_transport_lost") from None


@dataclass(frozen=True)
class Capabilities:
    provider: str
    role: str
    input_pcm: PCMFormat | None
    output_pcm: PCMFormat | None
    streaming: bool
    cancellation: bool
    max_session_s: int
    requires_key: bool
    cancellation_scope: str = "cooperative"


TONE = Capabilities("tone", "stt", TELEPHONY_PCM, None, True, True, 180, False, "quarantine_native_worker")
OLLAMA = Capabilities("ollama", "llm", None, None, True, True, 180, False)
QWEN = Capabilities("qwen", "tts", None, PCMFormat(24000), True, True, 180, False)
TELEPHONE_TTS = Capabilities("qwen", "tts", None, TELEPHONY_PCM, True, True, 180, False)
YANDEX = Capabilities("yandex", "duplex", TELEPHONY_PCM, TELEPHONY_PCM, True, True, 180, True)


class VoiceProvider(Protocol):
    capabilities: Capabilities


def validate_profile(mode, adapters: tuple[VoiceProvider, ...], duration_s=180):
    roles = {"local": ("stt", "llm", "tts"), "yandex": ("duplex",)}
    if mode == "probe":
        if adapters:
            raise ValueError("probe does not use providers")
        return
    if mode not in roles or len(adapters) != len(roles[mode]):
        raise ValueError("incompatible provider profile")
    for adapter, role in zip(adapters, roles[mode]):
        cap = getattr(adapter, "capabilities", None)
        if not isinstance(cap, Capabilities) or cap.role != role:
            raise ValueError("missing provider capability")
        if not cap.streaming or not cap.cancellation or not 0 < duration_s <= cap.max_session_s:
            raise ValueError("unsupported provider capability")
        if role in ("stt", "duplex") and (cap.input_pcm != TELEPHONY_PCM or adapter.input_format != TELEPHONY_PCM):
            raise ValueError("incompatible provider input PCM format")
        if role in ("tts", "duplex") and (cap.output_pcm != TELEPHONY_PCM or adapter.output_format != TELEPHONY_PCM):
            raise ValueError("incompatible provider output PCM format")
        if cap.requires_key and not adapter.credentials_ready():
            raise ProviderFailure(cap.provider, "missing_key")


def failure_reason(exc):
    if isinstance(exc, BudgetExceeded):
        return 'quota_exhausted'
    if isinstance(exc, ProviderFailure):
        return exc.reason
    if isinstance(exc, BaseExceptionGroup):
        reasons = [failure_reason(item) for item in exc.exceptions]
        for reason in ("quota_exhausted", "authentication", "missing_key", "provider_timeout", "provider_transport_lost", "provider_unavailable"):
            if reason in reasons:
                return reason
    if isinstance(exc, ValueError):
        return 'invalid_provider_format' if 'PCM' in str(exc) or 'format' in str(exc) or 'byte order' in str(exc) else 'ValueError'
    return type(exc).__name__
