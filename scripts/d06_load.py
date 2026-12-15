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
    out = args.out.absolute()
    out.mkdir(parents=True, exist_ok=False)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    head = commit.stdout.strip() if commit.returncode == 0 else None
    if not head or (os.getenv("GITHUB_SHA") and head != os.environ["GITHUB_SHA"]):
        raise RuntimeError("load runner requires exact checked-out git SHA")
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
            with (directory / "pytest.log").open("w", encoding="utf-8") as log:
                result = subprocess.run(command, cwd=ROOT, env=env, stdout=log,
                                        stderr=subprocess.STDOUT)
            evidence = sorted(p.name for p in directory.glob("*.json"))
            expected = ({"budget-scaling.json"} if name == "budget-profile" else
                        {"endurance-" + str(args.sessions) + ".json"} if name == "endurance" else
                        {"overload.json"} if name == "overload" else
                        {"random-faults.json"} if name == "faults" else
                        {"a02-restart.json", "d01-restart.json"})
            complete = set(evidence) == expected
            if complete:
                complete = all(json.loads((directory / filename).read_text(encoding="utf-8")).get("ok") is True
                               for filename in evidence)
            manifest["runs"].append({"name": name, "exit_code": result.returncode,
                                     "elapsed_s": round(time.perf_counter()-then, 3),
                                     "artifacts": evidence, "evidence_complete": complete})
            print(json.dumps(manifest["runs"][-1]), flush=True)
        manifest["ok"] = all(r["exit_code"] == 0 and r["evidence_complete"] for r in manifest["runs"])
    finally:
        manifest["elapsed_s"] = round(time.perf_counter()-started, 3)
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False),
                                           encoding="utf-8")
    print(json.dumps(manifest, indent=2, allow_nan=False))
    return 0 if manifest["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
