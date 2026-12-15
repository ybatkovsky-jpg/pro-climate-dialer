#!/usr/bin/env python3
"""Run the measured offline D06 profiles and preserve raw JSON/log evidence."""
import argparse
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENDURANCE = "tests/integration/test_d06_endurance.py"
FULL = "tests/integration/test_d03_full_path.py"
RESTARTS = (
    FULL + "::test_d06_a02_reconciliation_after_real_process_kill",
    FULL + "::test_d06_d01_real_process_kill_keeps_reservation",
)



def _exact_head():
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    head = commit.stdout.strip() if commit.returncode == 0 else None
    if not head or (os.getenv("GITHUB_SHA") and head != os.environ["GITHUB_SHA"]):
        raise RuntimeError("load runner requires exact checked-out git SHA")
    # HEAD alone does not identify a modified worktree. Check tracked files
    # (including staged changes); generated untracked reports are permitted.
    diff = subprocess.run(["git", "diff", "--quiet", "HEAD", "--"], cwd=ROOT)
    if diff.returncode != 0:
        raise RuntimeError("load runner requires clean tracked files")
    return head


def _validate_report(filename, report, args):
    """Check semantic evidence, not just filenames and a self-reported ok flag."""
    if not isinstance(report, dict) or report.get("ok") is not True:
        return False

    def equals(**fields):
        return all(type(report.get(key)) is type(value) and report.get(key) == value
                   for key, value in fields.items())

    if filename == "budget-scaling.json":
        series = report.get("series")
        return (isinstance(series, list) and len(series) == 3
                and all(isinstance(row, dict) and row.get("rows") == size
                        and all(isinstance(row.get(name), dict) and row[name].get("count") == 100
                                for name in ("old_python_sum", "sqlite_sum", "actual_reserve"))
                        for row, size in zip(series, (100, 500, 1000))))
    if filename == f"endurance-{args.sessions}.json":
        return equals(schema="d06-endurance-v1", requested=args.sessions,
                      admission_limit=1, state="shared_sqlite", history_mode=args.history,
                      profile_enabled=True, attempted=args.sessions, completed=args.sessions,
                      successful=args.sessions, durable_terminal=args.sessions,
                      durable_crm_confirmed=args.sessions, remote_crm_records=args.sessions,
                      failed=0, not_attempted=0, duplicate_originate=0, duplicate_crm=0,
                      duplicate_uuid=0, unresolved_slots=0, resource_cleanup_failures=0) and (
            isinstance(report.get("calls"), list) and len(report["calls"]) == args.sessions)
    if filename == "overload.json":
        return equals(schema="d06-overload-v1", admission_limit=1,
                      requested_contenders=args.overload, rejected=args.overload,
                      rejected_observed=args.overload, admitted=2, peak_active_slots=1,
                      extra_originate=0, extra_budget_reservations=0, extra_crm=0)
    if filename == "random-faults.json":
        return equals(schema="d06-random-faults-v1", seed=args.seed,
                      executed=args.fault_rounds * 5, failed_calls=args.fault_rounds * 5,
                      crm_recovered=args.fault_rounds,
                      retained_unresolved=args.fault_rounds * 4,
                      resource_cleanup_failures=0)
    if filename == "a02-restart.json":
        decisions = report.get("decisions")
        return (equals(scenario="real_process_kill_a02", original_originate=1,
                       duplicate_originate=0, terminal_records=1, crm_writes=0,
                       old_slot_released=True)
                and isinstance(decisions, list)
                and all(isinstance(row, dict) for row in decisions)
                and [(row.get("status"), row.get("decision")) for row in decisions] ==
                    [(409, "channel_exists"), (503, "unavailable"),
                     (503, "unavailable"), (200, "released")])
    if filename == "d01-restart.json":
        return equals(scenario="real_process_kill_d01", original_originate=1,
                      duplicate_originate=0, crm_writes=0, old_slot_released=False,
                      outcome="unresolved_slot_retained") and report.get("recovery_ms") is None
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=int, choices=(10, 100, 500, 1000), required=True)
    parser.add_argument("--overload", type=int, default=64)
    parser.add_argument("--fault-rounds", type=int, default=3)
    parser.add_argument("--restart-rounds", type=int, default=3)
    parser.add_argument("--seed", type=int, default=20261215)
    parser.add_argument("--history", choices=("memory", "stream"), default=os.getenv("D06_HISTORY_MODE", "stream"))
    parser.add_argument("--out", type=Path, required=True, help="new directory for evidence")
    args = parser.parse_args(argv)
    if not 2 <= args.overload <= 1000 or not 1 <= args.fault_rounds <= 100 or not 1 <= args.restart_rounds <= 100:
        parser.error("overload 2..1000; fault/restart rounds 1..100")
    if args.history not in ("memory", "stream"):
        parser.error("invalid history mode")
    head = _exact_head()
    out = args.out.absolute()
    out.mkdir(parents=True, exist_ok=False)
    manifest = {"schema": "d06-load-run-v2", "head_sha": head,
                "ci_run_id": os.getenv("GITHUB_RUN_ID"), "history_mode": args.history,
                "phase_profiling": True,
                "platform": platform.platform(), "python": platform.python_version(),
                "sessions": args.sessions, "overload": args.overload, "fault_rounds": args.fault_rounds,
                "restart_rounds": args.restart_rounds, "seed": args.seed, "runs": [], "ok": False}
    started = time.perf_counter()
    commands = [
        ("budget-profile", ["tests/integration/test_c03_accounting.py::test_d06_budget_scaling_profile"]),
        ("endurance", [ENDURANCE + "::test_d06_measured_endurance"]),
        ("overload", [ENDURANCE + "::test_d06_measured_overload"]),
        ("faults", [ENDURANCE + "::test_d06_measured_random_faults"]),
        *((f"restart-{n+1}", list(RESTARTS)) for n in range(args.restart_rounds)),
    ]
    try:
        for name, nodes in commands:
            directory = out / name
            directory.mkdir()
            env = dict(os.environ, D06_METRICS_DIR=str(directory),
                       D06_HISTORY_MODE=args.history, D06_PROFILE="1",
                       D06_ENDURANCE_SESSIONS=str(args.sessions),
                       D06_OVERLOAD_ATTEMPTS=str(args.overload),
                       D06_FAULT_ROUNDS=str(args.fault_rounds), D06_FAULT_SEED=str(args.seed))
            command = [sys.executable, "-m", "pytest", "-q", "-s", *nodes]
            print("D06:", name, flush=True)
            then = time.perf_counter()
            # Run synchronously, saving actual test stdout and stderr even on
            # failure. Never replace a failed/absent measurement with a value.
            exit_code = None
            evidence_error = None
            with (directory / "pytest.log").open("w", encoding="utf-8") as log:
                try:
                    result = subprocess.run(command, cwd=ROOT, env=env, stdout=log,
                                            stderr=subprocess.STDOUT)
                    exit_code = result.returncode
                except OSError as exc:
                    evidence_error = type(exc).__name__
                    log.write("Unable to start pytest: " + evidence_error + "\n")
            evidence = sorted(p.name for p in directory.glob("*.json"))
            expected = ({"budget-scaling.json"} if name == "budget-profile" else
                        {"endurance-" + str(args.sessions) + ".json"} if name == "endurance" else
                        {"overload.json"} if name == "overload" else
                        {"random-faults.json"} if name == "faults" else
                        {"a02-restart.json", "d01-restart.json"})
            complete = set(evidence) == expected
            if complete:
                try:
                    complete = all(_validate_report(filename,
                        json.loads((directory / filename).read_text(encoding="utf-8")), args)
                        for filename in evidence)
                    if not complete:
                        evidence_error = "semantic_evidence_mismatch"
                except (OSError, ValueError, TypeError):
                    complete = False
                    evidence_error = "unreadable_evidence"
            else:
                evidence_error = evidence_error or "missing_or_unexpected_artifacts"
            manifest["runs"].append({"name": name, "exit_code": exit_code,
                                     "elapsed_s": round(time.perf_counter()-then, 3),
                                     "artifacts": evidence, "evidence_complete": complete,
                                     "evidence_error": evidence_error})
            print(json.dumps(manifest["runs"][-1]), flush=True)
        # No successful manifest if tracked code changed during the run.
        manifest["ok"] = (len(manifest["runs"]) == len(commands)
                          and all(r["exit_code"] == 0 and r["evidence_complete"] for r in manifest["runs"])
                          and _exact_head() == head)
    finally:
        manifest["elapsed_s"] = round(time.perf_counter()-started, 3)
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False),
                                           encoding="utf-8")
    print(json.dumps(manifest, indent=2, allow_nan=False))
    return 0 if manifest["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
