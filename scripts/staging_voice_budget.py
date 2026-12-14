#!/usr/bin/env python3
"""Configure or inspect a local estimated-spend budget, or settle a confirmed call.

The operator supplies approved amounts and independently reconciled usage.
This is not a provider balance check and performs no network operations.
"""
import argparse
import json
from uuid import UUID

from core.voice_budget import VoiceBudget
from core.staging_budget_args import budget_rub


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, help="existing private staging SQLite file")
    actions = parser.add_subparsers(dest="action", required=True)
    configure = actions.add_parser("configure")
    configure.add_argument("--period", required=True)
    configure.add_argument("--limit-rub", required=True)
    summary = actions.add_parser("summary")
    summary.add_argument("--period", required=True)
    settle = actions.add_parser("settle")
    settle.add_argument("--session", required=True)
    settle.add_argument("--tariff-revision", required=True)
    settle.add_argument("--final-rub", required=True)
    settle.add_argument("--confirm-reconciled-usage", action="store_true")
    register = actions.add_parser("register-tariff")
    register.add_argument("--file", required=True)
    reconcile = actions.add_parser("reconcile")
    reconcile.add_argument("--session", required=True)
    reconcile.add_argument("--file", required=True)
    inspect = actions.add_parser("inspect")
    inspect.add_argument("--session", required=True)
    args = parser.parse_args()
    budget = VoiceBudget(args.state)
    try:
        if args.action == "configure":
            budget.configure_period(args.period, budget_rub(args.limit_rub))
            print(json.dumps(budget.summary(args.period)))
        elif args.action == "summary":
            print(json.dumps(budget.summary(args.period)))
        elif args.action in ("register-tariff","reconcile","inspect"):
            from core import voice_accounting as accounting
            from core.voice_cost import Rate
            from pathlib import Path
            budget.initialize()
            with budget._transaction() as db:
                if args.action=="register-tariff":
                    data=json.loads(Path(args.file).read_text(encoding="utf-8"))
                    accounting.register(db,data["revision"],data["effective_from"],data["effective_until"],
                                        {k:Rate(**v) for k,v in data["rates"].items()})
                    result={"revision":data["revision"]}
                elif args.action=="reconcile":
                    data=json.loads(Path(args.file).read_text(encoding="utf-8"))
                    result=accounting.reconcile(db,str(UUID(args.session)),data["duration_ms"],data["meters"],data["evidence"])
                else:
                    result=accounting.status(db,str(UUID(args.session)))
            print(json.dumps(result,ensure_ascii=False))
        else:
            if not args.confirm_reconciled_usage:
                parser.error("independent terminal usage reconciliation required")
            budget.settle(str(UUID(args.session)), args.tariff_revision,
                          budget_rub(args.final_rub), require_terminal=True)
            print(json.dumps({"status": "settled", "kind": "operator_reconciled_not_invoice"}))
    except Exception as exc:
        print("Budget operation stopped:", type(exc).__name__)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
