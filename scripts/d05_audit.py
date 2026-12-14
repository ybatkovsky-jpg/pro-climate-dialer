"""D05: machine-checkable part of the final offline audit.

Reads the acceptance registry (docs/OFFLINE_EXECUTION_PLAN.md), verifies that
every offline task A01..D05 is marked accepted, that no skip/xfail markers were
introduced into the tests, and that the D-task documents exist. It never
touches the network or any live system.
"""
import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "docs" / "OFFLINE_EXECUTION_PLAN.md"
EXPECTED = (
    [f"A{i:02d}" for i in range(1, 6)]
    + [f"B{i:02d}" for i in range(1, 10)]
    + [f"C{i:02d}" for i in range(1, 5)]
    + [f"D{i:02d}" for i in range(1, 6)]
)
CHECKBOX = re.compile(r"^- \[([ xX])\] ([A-D]\d{2})\.", re.MULTILINE)
SKIP_PATTERNS = (
    "pytest.mark.skip", "pytest.mark.xfail", "pytest.skip(", "unittest.skip",
    "self.skipTest(",
)
REQUIRED_DOCS = (
    "docs/D01_SMOKE_OPERATOR.md", "docs/D02_SECURITY.md",
    "docs/D03_LOAD.md", "docs/D04_DEPLOY.md", "docs/D05_FINAL_AUDIT.md",
)


def _test_files():
    tests = ROOT / "tests"
    if not tests.is_dir():
        return []
    return sorted(p for p in tests.rglob("*.py") if "__pycache__" not in p.parts)


def audit():
    accepted, open_tasks = [], []
    if PLAN.is_file():
        text = PLAN.read_text(encoding="utf-8")
        for mark, task in CHECKBOX.findall(text):
            (accepted if mark.lower() == "x" else open_tasks).append(task)
    missing_tasks = [task for task in EXPECTED if task not in accepted + open_tasks]
    skip_hits = []
    for path in _test_files():
        content = path.read_text(encoding="utf-8", errors="replace")
        for marker in SKIP_PATTERNS:
            if marker in content:
                skip_hits.append({"file": str(path.relative_to(ROOT)), "marker": marker})
    docs_missing = [name for name in REQUIRED_DOCS if not (ROOT / name).is_file()]
    report = {
        "ok": (not open_tasks and not missing_tasks and not skip_hits
               and not docs_missing),
        "offline_tasks_expected": len(EXPECTED),
        "accepted": sorted(accepted),
        "accepted_count": len(accepted),
        "open_offline": sorted(open_tasks),
        "missing_tasks": missing_tasks,
        "skip_or_xfail": skip_hits,
        "docs_missing": docs_missing,
    }
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="D05 final offline audit check")
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args(argv)
    report = audit()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"accepted={report['accepted_count']}/{report['offline_tasks_expected']} "
              f"open={report['open_offline']} skip_hits={len(report['skip_or_xfail'])} "
              f"docs_missing={report['docs_missing']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
