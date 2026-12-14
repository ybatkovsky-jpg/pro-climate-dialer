"""Explicit approved test-call budget parameters; no embedded vendor prices."""
import re
from .voice_budget import amount


def budget_rub(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?", value):
        raise ValueError("RUB decimal string required")
    from decimal import Decimal
    return amount(int(Decimal(value) * 1000000))


def add_budget_arguments(parser):
    parser.add_argument("--budget-period", help="explicit approved budget period")
    parser.add_argument("--tariff-revision", help="approved tariff or test cost revision")
    parser.add_argument("--reserve-rub", help="conservative cost reserve for the entire call and provider session")


def budget_from_args(args):
    if not all((args.budget_period, args.tariff_revision, args.reserve_rub)):
        raise ValueError("explicit budget period, tariff revision and reserve required")
    reserve = budget_rub(args.reserve_rub)
    if reserve <= 0:
        raise ValueError("positive approved call estimate required")
    return args.budget_period, args.tariff_revision, reserve
