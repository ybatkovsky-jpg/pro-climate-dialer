"""Per-operation usage observations, not invoices or provider balance.

A failed/cancelled request stays unconfirmed. Observed counts may be partial.
Keep one ledger per session; no prompts, transcripts, audio or credentials.
"""
from dataclasses import dataclass, field
from .voice_cost import MAX_COUNT


def _count(value):
    if type(value) is not int or not 0 <= value <= MAX_COUNT:
        raise ValueError("invalid observed usage")
    return value


@dataclass
class OperationUsage:
    kind: str
    observed: dict = field(default_factory=dict)
    complete: bool = False

    def add(self, name, value):
        if self.complete:
            raise RuntimeError("usage already finalized")
        self.observed[name] = _count(self.observed.get(name, 0) + _count(value))

    def set(self, name, value):
        if self.complete:
            raise RuntimeError("usage already finalized")
        self.observed[name] = _count(value)

    def finish(self):
        self.complete = True


class UsageLedger:
    def __init__(self, max_operations=512):
        if type(max_operations) is not int or not 1 <= max_operations <= 4096:
            raise ValueError("invalid usage ledger capacity")
        self.max_operations = max_operations
        self._operations = []

    def begin(self, kind):
        if kind not in ("tone_stt", "ollama_llm", "qwen_tts"):
            raise ValueError("unknown usage operation")
        if len(self._operations) >= self.max_operations:
            raise RuntimeError("usage ledger full")
        event = OperationUsage(kind)
        self._operations.append(event)
        return event

    def snapshot(self):
        return {
            "kind": "observed_usage_not_invoice",
            "operations": [
                {"kind": op.kind, "transport_complete": op.complete,
                 "observed": dict(op.observed)}
                for op in self._operations
            ],
            "unconfirmed_operations": sum(not op.complete for op in self._operations),
        }
