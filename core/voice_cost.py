"""Exact, versioned estimated voice costs. No embedded vendor prices.

Usage counts are nonnegative integers in explicit units (e.g. audio ms,
tokens, Unicode characters, call ms). Rates must be approved from actual
contracts, with correct rounding scope and tax treatment before live use.
A zero rate is allowed only when explicitly configured.
"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, localcontext

MAX_COUNT = 10**12
MAX_MICRORUB = 10**16


@dataclass(frozen=True)
class Rate:
    unit: str
    block: int
    rub_per_block: str
    round_up_blocks: bool

    def __post_init__(self):
        if not isinstance(self.unit, str) or not self.unit:
            raise ValueError("unit required")
        if type(self.block) is not int or not 1 <= self.block <= MAX_COUNT:
            raise ValueError("invalid billing block")
        if type(self.round_up_blocks) is not bool:
            raise ValueError("explicit rounding policy required")
        if not isinstance(self.rub_per_block, str) or len(self.rub_per_block) > 40:
            raise ValueError("rate must be a decimal string")
        value = Decimal(self.rub_per_block)
        if not value.is_finite() or not 0 <= value <= 10**6 or value.as_tuple().exponent < -6:
            raise ValueError("invalid RUB rate")

    def estimate_microrub(self, count):
        if type(count) is not int or not 0 <= count <= MAX_COUNT:
            raise ValueError("invalid usage count")
        with localcontext() as ctx:
            ctx.prec = 48
            blocks = (count + self.block - 1) // self.block if self.round_up_blocks else Decimal(count) / self.block
            amount = (Decimal(blocks) * Decimal(self.rub_per_block) * 10**6).to_integral_value(rounding=ROUND_CEILING)
        if amount > MAX_MICRORUB:
            raise ValueError("cost exceeds accounting limit")
        return int(amount)


@dataclass(frozen=True)
class Usage:
    meter: str
    unit: str
    count: int | None  # None = unavailable, not zero


class Tariff:
    def __init__(self, revision, rates):
        if not isinstance(revision, str) or not revision:
            raise ValueError("tariff revision required")
        self.revision = revision
        from types import MappingProxyType
        if not rates or any(not isinstance(k, str) or not k or not isinstance(v, Rate)
                            for k, v in rates.items()):
            raise ValueError("explicit tariff meters required")
        self.rates = MappingProxyType(dict(rates))

    def estimate(self, usage):
        """One record per required meter and its configured billing scope.

        A missing meter makes the total unknown; never substitute zero.
        Per-request rounding must be metered per request before aggregation.
        """
        records = {}
        for item in usage:
            if not isinstance(item, Usage) or item.meter in records or item.meter not in self.rates:
                raise ValueError("unknown or duplicate usage meter")
            records[item.meter] = item
        rows = {}
        missing = []
        for meter, rate in self.rates.items():
            item = records.get(meter)
            if item is not None and item.unit != rate.unit:
                raise ValueError("usage unit mismatch")
            count = item.count if item is not None else None
            if count is None:
                rows[meter] = None
                missing.append(meter)
            else:
                rows[meter] = rate.estimate_microrub(count)
        known = sum(v for v in rows.values() if v is not None)
        if known > MAX_MICRORUB:
            raise ValueError("cost exceeds accounting limit")
        return {
            "tariff_revision": self.revision,
            "currency": "RUB",
            "kind": "estimate_not_invoice",
            "cost_microrub": rows,
            "known_microrub": known,
            "total_microrub": None if missing else known,
            "missing_meters": sorted(missing),
        }
