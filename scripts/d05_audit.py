"""D05: machine-checkable part of the final offline audit.

Reads the acceptance registry (docs/OFFLINE_EXECUTION_PLAN.md) and verifies:
- every offline task A01..D05 is marked accepted exactly once;
- each accepted line carries evidence: a CI run id and (except for the base
  B01..B05 rows) an accepted SHA; every SHA exists in git when git is available;
- no skip/xfail markers were introduced into the tests and no pytest config
  silently deselects/ignores tests; the tests directory exists;
- the D-task documents exist;
- with `--check-ci` every recorded run is fetched via `gh`: conclusion success,
  branch dev/voice-stability, required jobs offline + legacy-collection (and
  every job present) success, and headSha matches an accepted SHA when the
  registry line names one.

Statuses are reported separately (registry_valid, tests_verified, docs_verified,
git_verified, ci_verified). `ok` is true only when everything, including the CI
evidence, has been verified. It never touches the network unless --check-ci.
"""
import argparse
import json
import os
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
SHA_GROUP_RE = re.compile(r"SHA\s+((?:[0-9a-f]{7,40})(?:\s*\+\s*[0-9a-f]{7,40})*)")
SHA_RE = re.compile(r"[0-9a-f]{7,40}")
CI_RE = re.compile(r"CI\s+([\d\s,и]+)")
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
REQUIRED_JOBS = ("offline", "legacy-collection")
BRANCH = "dev/voice-stability"


def _test_files(root):
    tests = root / "tests"
    if not tests.is_dir():
        return []
    return sorted(p for p in tests.rglob("*.py") if "__pycache__" not in p.parts)


def _git(root, *args):
    try:
        return subprocess.run(["git", "-C", str(root), *args],
                              capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_available(root):
    result = _git(root, "rev-parse", "--is-inside-work-tree")
    return bool(result is not None and result.returncode == 0)


def _git_commit_exists(root, sha):
    result = _git(root, "cat-file", "-e", f"{sha}^{{commit}}")
    if result is None:
        return None
    return result.returncode == 0


def _git_shallow(root):
    result = _git(root, "rev-parse", "--is-shallow-repository")
    return bool(result is not None and result.returncode == 0
                and result.stdout.strip() == b"true")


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


def _ci_run_info(run_id):
    try:
        result = subprocess.run(
            ["gh", "run", "view", str(run_id), "--json",
             "headSha,headBranch,conclusion,jobs,url"],
            capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except ValueError:
        return None


def _run_ids(rest):
    match = CI_RE.search(rest)
    if not match:
        return []
    return [token for token in re.findall(r"\d{6,}", match.group(1))]


def _check_runs(evidence, problems):
    states = {}
    ok = True
    for task in sorted(evidence):
        shas = evidence[task]["shas"]
        for run_id in evidence[task]["ci"]:
            key = f"{task}:{run_id}"
            if key in states:
                continue
            # A running workflow cannot certify its own success. Never query
            # or silently accept a self-reference in the acceptance registry.
            if run_id == os.environ.get("GITHUB_RUN_ID"):
                message = "current CI run cannot be historical acceptance evidence"
                states[key] = {"ok": False, "problems": [message]}
                problems.append(f"{task} CI {run_id}: {message}")
                ok = False
                continue
            info = _ci_run_info(run_id)
            run_problems = []
            if info is None:
                run_problems.append("gh run view failed")
            else:
                if info.get("conclusion") != "success":
                    run_problems.append(f"conclusion={info.get('conclusion')}")
                if info.get("headBranch") != BRANCH:
                    run_problems.append(f"branch={info.get('headBranch')}")
                jobs = {job.get("name"): job.get("conclusion") for job in info.get("jobs", [])}
                for required in REQUIRED_JOBS:
                    if jobs.get(required) != "success":
                        run_problems.append(f"job {required}={jobs.get(required)}")
                for name, conclusion in jobs.items():
                    if conclusion != "success":
                        run_problems.append(f"job {name}={conclusion}")
                if shas and task not in BASE_TASKS:
                    head = str(info.get("headSha") or "")
                    if not any(head.startswith(sha) for sha in shas):
                        run_problems.append(
                            f"headSha {head[:12]} does not match accepted SHA(s)")
            states[key] = {"ok": not run_problems, "problems": run_problems}
            if run_problems:
                ok = False
                problems.append(f"{task} CI {run_id}: " + "; ".join(run_problems))
    return states, ok


def audit(root=None, *, check_ci=False):
    root = Path(root) if root is not None else ROOT
    plan = root / PLAN_REL
    accepted, open_tasks, problems, duplicates = [], [], [], []
    evidence = {}
    seen = set()
    if not plan.is_file():
        problems.append("registry missing")
    else:
        for line in plan.read_text(encoding="utf-8").splitlines():
            match = TASK_LINE.match(line)
            if not match:
                continue
            mark, task, rest = match.groups()
            if task in seen:
                duplicates.append(task)
            seen.add(task)
            if mark.lower() == "x":
                accepted.append(task)
            else:
                open_tasks.append(task)
            sha_group = SHA_GROUP_RE.search(rest)
            shas = SHA_RE.findall(sha_group.group(1)) if sha_group else []
            record = evidence.setdefault(task, {"shas": [], "ci": []})
            record["shas"] = sorted(set(shas))
            record["ci"] = _run_ids(rest)
            if mark.lower() != "x":
                continue
            if not record["ci"]:
                problems.append(f"{task}: CI run missing")
            if task not in BASE_TASKS and not record["shas"]:
                problems.append(f"{task}: accepted SHA missing")
    for task in sorted(set(duplicates)):
        problems.append(f"{task}: duplicated registry entry")
    open_tasks = sorted(set(open_tasks))
    if open_tasks:
        problems.append("open offline tasks: " + ",".join(open_tasks))
    missing_tasks = [task for task in EXPECTED if task not in accepted + open_tasks]
    if missing_tasks:
        problems.append("tasks missing from registry: " + ",".join(missing_tasks))
    registry_valid = not problems
    git_ok = _git_available(root)
    shallow = _git_shallow(root) if git_ok else False
    shas_to_check = sorted({sha for task in accepted
                            for sha in evidence.get(task, {}).get("shas", [])})
    git_verified = False
    if git_ok:
        missing = [sha for sha in shas_to_check if not _git_commit_exists(root, sha)]
        for sha in missing:
            problems.append(f"SHA {sha} not found in git history")
        git_verified = not missing and bool(shas_to_check)
    tests_dir_ok = (root / "tests").is_dir()
    skip_hits = _skip_hits(root)
    config_hits = _config_filters(root)
    if not tests_dir_ok:
        problems.append("tests directory missing")
    tests_verified = tests_dir_ok and not skip_hits and not config_hits
    docs_missing = [name for name in REQUIRED_DOCS if not (root / name).is_file()]
    docs_verified = not docs_missing
    ci_state, ci_ok = {}, None
    if check_ci:
        ci_state, ci_ok = _check_runs(evidence, problems)
    report = {
        "registry_valid": registry_valid,
        "tests_verified": tests_verified,
        "docs_verified": docs_verified,
        "git_verified": git_verified,
        "git_shallow": shallow,
        "ci_verified": ci_ok,
        "ok": registry_valid and tests_verified and docs_verified
              and git_verified and ci_ok is True,
        "offline_tasks_expected": len(EXPECTED),
        "accepted": sorted(accepted),
        "accepted_count": len(accepted),
        "open_offline": open_tasks,
        "missing_tasks": missing_tasks,
        "duplicates": sorted(set(duplicates)),
        "problems": problems,
        "evidence": {t: evidence[t] for t in sorted(evidence)},
        "git_sha_checked": len(shas_to_check) if git_ok else 0,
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
              f"registry_valid={report['registry_valid']} tests_verified={report['tests_verified']} "
              f"docs_verified={report['docs_verified']} git_verified={report['git_verified']} "
              f"ci_verified={report['ci_verified']} problems={len(report['problems'])}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
