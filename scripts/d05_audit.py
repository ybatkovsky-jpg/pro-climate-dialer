"""D05: machine-checkable part of the final offline audit.

Reads the acceptance registry (docs/OFFLINE_EXECUTION_PLAN.md) and verifies:
- every offline task A01..D05 is marked accepted;
- each accepted line carries evidence: a CI run id and (except for the base
  B01..B05 rows) an accepted SHA; the SHA exists in git when git is available;
- no skip/xfail markers were introduced into the tests and no pytest config
  silently deselects/ignores tests;
- the D-task documents exist.

It never touches the network or any live system. `--check-ci` additionally asks
`gh run view <id>` for the conclusion (operator/CI option).
"""
import argparse
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = (
    [f"A{i:02d}" for i in range(1, 6)]
    + [f"B{i:02d}" for i in range(1, 10)]
    + [f"C{i:02d}" for i in range(1, 5)]
    + [f"D{i:02d}" for i in range(1, 6)]
)
BASE_TASKS = {f"B{i:02d}" for i in range(1, 6)}
PLAN_REL = "docs/OFFLINE_EXECUTION_PLAN.md"
TASK_LINE = re.compile(r"^- \[([ xX])\] ([A-D]\d{2})\.(.*)$")
SHA_RE = re.compile(r"SHA\s+([0-9a-f]{7,40})")
CI_RE = re.compile(r"CI\s+(\d{6,})")
SKIP_PATTERNS = (
    re.compile(r"\bmark\s*\.\s*(?:skip|skipif|xfail)\b"),
    re.compile(r"\bpytest\s*\.\s*(?:skip|xfail|importorskip)\b"),
    re.compile(r"\bunittest\s*\.\s*skip"),
    re.compile(r"\bskipTest\s*\("),
    re.compile(r"\bimportorskip\s*\("),
)
PYTEST_CONFIGS = ("pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml")
CONFIG_FILTERS = ("--deselect", "--ignore", "--maxfail", " -k ", "addopts", "desel")
REQUIRED_DOCS = (
    "docs/D01_SMOKE_OPERATOR.md", "docs/D02_SECURITY.md",
    "docs/D03_LOAD.md", "docs/D04_DEPLOY.md", "docs/D05_FINAL_AUDIT.md",
)


def _test_files(root):
    tests = root / "tests"
    if not tests.is_dir():
        return []
    return sorted(p for p in tests.rglob("*.py") if "__pycache__" not in p.parts)


def _git_commit_exists(root, sha):
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "cat-file", "-e", f"{sha}^{{commit}}"],
            capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 0:
        return True
    if b"not a git repository" in result.stderr.lower():
        return None
    return False


def _git_available(root):
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _skip_hits(root):
    hits = []
    for path in _test_files(root):
        content = path.read_text(encoding="utf-8", errors="replace")
        for pattern in SKIP_PATTERNS:
            if pattern.search(content):
                hits.append({"file": str(path.relative_to(root)),
                             "marker": pattern.pattern})
    return hits


def _config_filters(root):
    hits = []
    for name in PYTEST_CONFIGS:
        path = root / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if name == "pyproject.toml":
            section = []
            inside = False
            for line in text.splitlines():
                header = line.strip()
                if header.startswith("[") and header.endswith("]"):
                    inside = header == "[tool.pytest.ini_options]"
                    continue
                if inside:
                    section.append(line)
            text = "\n".join(section)
        for marker in CONFIG_FILTERS:
            if marker in text:
                hits.append({"file": name, "marker": marker.strip()})
    return hits


def _check_ci(run_id):
    try:
        result = subprocess.run(
            ["gh", "run", "view", str(run_id), "--json", "conclusion"],
            capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout).get("conclusion")
    except ValueError:
        return None


def audit(root=None, *, check_ci=False):
    root = Path(root) if root is not None else ROOT
    plan = root / PLAN_REL
    accepted, open_tasks, problems = [], [], []
    evidence = {}
    if not plan.is_file():
        problems.append("registry missing")
    else:
        for line in plan.read_text(encoding="utf-8").splitlines():
            match = TASK_LINE.match(line)
            if not match:
                continue
            mark, task, rest = match.groups()
            if mark.lower() == "x":
                accepted.append(task)
            else:
                open_tasks.append(task)
            record = evidence.setdefault(task, {"sha": None, "ci": None})
            sha = SHA_RE.search(rest)
            ci = CI_RE.search(rest)
            if sha:
                record["sha"] = sha.group(1)
            if ci:
                record["ci"] = ci.group(1)
            if mark.lower() != "x":
                continue
            if not ci:
                problems.append(f"{task}: CI run missing")
            if task not in BASE_TASKS and not sha:
                problems.append(f"{task}: accepted SHA missing")
    if open_tasks:
        problems.append("open offline tasks: " + ",".join(sorted(open_tasks)))
    missing_tasks = [task for task in EXPECTED if task not in accepted + open_tasks]
    if missing_tasks:
        problems.append("tasks missing from registry: " + ",".join(missing_tasks))
    git_ok = _git_available(root)
    sha_checked = 0
    if git_ok:
        for task in accepted:
            sha = evidence.get(task, {}).get("sha")
            if not sha:
                continue
            exists = _git_commit_exists(root, sha)
            if exists is False:
                problems.append(f"{task}: SHA {sha} not found in git")
            elif exists is True:
                sha_checked += 1
    ci_state = {}
    if check_ci:
        seen = set()
        for task in accepted:
            run_id = evidence.get(task, {}).get("ci")
            if not run_id or run_id in seen:
                continue
            seen.add(run_id)
            conclusion = _check_ci(run_id)
            ci_state[run_id] = conclusion
            if conclusion != "success":
                problems.append(f"{task}: CI {run_id} conclusion={conclusion}")
    skip_hits = _skip_hits(root)
    config_hits = _config_filters(root)
    docs_missing = [name for name in REQUIRED_DOCS if not (root / name).is_file()]
    report = {
        "ok": not problems and not skip_hits and not config_hits and not docs_missing,
        "offline_tasks_expected": len(EXPECTED),
        "accepted": sorted(accepted),
        "accepted_count": len(accepted),
        "open_offline": sorted(open_tasks),
        "missing_tasks": missing_tasks,
        "problems": problems,
        "evidence": {t: evidence[t] for t in sorted(evidence)},
        "git_sha_checked": sha_checked,
        "skip_or_xfail": skip_hits,
        "pytest_config_filters": config_hits,
        "docs_missing": docs_missing,
        "ci_check": ci_state,
    }
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="D05 final offline audit check")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--check-ci", action="store_true",
                        help="verify each CI run via gh (needs network/auth)")
    parser.add_argument("--root", help="repository root to audit")
    args = parser.parse_args(argv)
    report = audit(args.root, check_ci=args.check_ci)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"accepted={report['accepted_count']}/{report['offline_tasks_expected']} "
              f"open={report['open_offline']} problems={len(report['problems'])} "
              f"skip_hits={len(report['skip_or_xfail'])} docs_missing={report['docs_missing']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
