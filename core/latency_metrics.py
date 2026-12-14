"""Bounded latency samples and nearest-rank percentiles."""
from collections import deque
import math


class LatencySamples:
    def __init__(self, capacity=4096):
        if type(capacity) is not int or capacity < 1:
            raise ValueError("invalid capacity")
        self._samples = deque(maxlen=capacity)
        self.count = 0

    def add(self, milliseconds):
        value = float(milliseconds)
        if not math.isfinite(value) or value < 0:
            raise ValueError("invalid latency")
        self._samples.append(value)
        self.count += 1

    def summary(self):
        ordered = sorted(self._samples)
        n = len(ordered)
        def percentile(p):
            return round(ordered[max(0, math.ceil(p * n) - 1)], 3) if n else None
        return {
            "count": self.count,
            "sample_count": n,
            "p50_ms": percentile(.50),
            "p95_ms": percentile(.95),
            "p99_ms": percentile(.99),
            "max_ms": round(ordered[-1], 3) if n else None,
        }
