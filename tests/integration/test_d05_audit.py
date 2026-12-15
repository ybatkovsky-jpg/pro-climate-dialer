"""D05: machine-checkable audit invariants (registry + evidence, skip/xfail, docs)."""
from scripts import d05_audit

BASE = {"B01", "B02", "B03", "B04", "B05"}
TASKS = ([f"A{i:02d}" for i in range(1, 6)] + [f"B{i:02d}" for i in range(1, 10)]
         + [f"C{i:02d}" for i in range(1, 5)] + [f"D{i:02d}" for i in range(1, 6)])


def _tree(tmp_path, *, tasks=TASKS, skip=(), docs_missing=(), config=None, evidence=True):
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "tests").mkdir()
    lines = ["# registry"]
    for task in tasks:
        if task in BASE:
            lines.append(f"- [x] {task}. base; CI 123456789.")
        elif evidence:
            lines.append(f"- [x] {task}. accepted; SHA 1721978, CI 49325578718 success.")
        else:
            lines.append(f"- [x] {task}. accepted; CI 49325578718 success.")
    (root / "docs" / "OFFLINE_EXECUTION_PLAN.md").write_text(
        "\n".join(lines) + "\n", encoding="utf-8")
    for name in ("D01_SMOKE_OPERATOR.md", "D02_SECURITY.md", "D03_LOAD.md",
                 "D04_DEPLOY.md", "D05_FINAL_AUDIT.md"):
        if name not in docs_missing:
            (root / "docs" / name).write_text("doc", encoding="utf-8")
    if skip:
        (root / "tests" / "test_bad.py").write_text(
            "import pytest\n\n@pytest.mark." + skip[0] + "\ndef test_bad():\n    assert False\n",
            encoding="utf-8")
    if config:
        (root / "pytest.ini").write_text("[pytest]\n" + config + "\n", encoding="utf-8")
    return root


def test_d05_audit_accepts_evidence_backed_registry(tmp_path):
    report = d05_audit.audit(_tree(tmp_path))
    # A temp tree has no git history and CI is not checked without --check-ci,
    # so only the registry/tests/docs statuses can be confirmed there.
    assert report["registry_valid"] is True
    assert report["tests_verified"] is True
    assert report["docs_verified"] is True
    assert report["git_verified"] is False
    assert report["git_shallow"] is False
    assert report["ci_verified"] is None
    assert report["ok"] is False
    assert report["accepted_count"] == 23
    assert report["open_offline"] == [] and report["problems"] == []


def test_d05_real_repository_registry_is_valid():
    report = d05_audit.audit()
    assert report["registry_valid"] is True, report["problems"]
    assert report["tests_verified"] is True
    assert report["docs_verified"] is True
    assert report["skip_or_xfail"] == []
    assert report["pytest_config_filters"] == []


def test_d05_audit_flags_duplicate_entries(tmp_path):
    root = _tree(tmp_path)
    plan = root / "docs" / "OFFLINE_EXECUTION_PLAN.md"
    plan.write_text(plan.read_text(encoding="utf-8")
                    + "- [x] D05. accepted; SHA 1721978, CI 49325578718 success.\n",
                    encoding="utf-8")
    report = d05_audit.audit(root)
    assert report["registry_valid"] is False
    assert "D05" in report["duplicates"]


def test_d05_audit_flags_missing_tests_directory(tmp_path):
    root = _tree(tmp_path)
    (root / "tests").rmdir()
    report = d05_audit.audit(root)
    assert report["tests_verified"] is False
    assert any("tests directory missing" in p for p in report["problems"])


def test_d05_audit_flags_missing_sha_evidence(tmp_path):
    root = _tree(tmp_path, evidence=False)
    report = d05_audit.audit(root)
    assert report["ok"] is False
    assert any("accepted SHA missing" in problem for problem in report["problems"])


def test_d05_audit_flags_open_task_and_missing_task(tmp_path):
    report = d05_audit.audit(_tree(tmp_path, tasks=[t for t in TASKS if t != "D05"]))
    assert report["ok"] is False
    assert "missing" in " ".join(report["problems"])


def test_d05_audit_flags_xfail_marker(tmp_path):
    report = d05_audit.audit(_tree(tmp_path, skip=["xfail"]))
    assert report["ok"] is False
    assert report["skip_or_xfail"]


def test_d05_audit_flags_pytest_config_filter(tmp_path):
    report = d05_audit.audit(_tree(tmp_path, config="addopts = -k not_slow --deselect tests/x.py"))
    assert report["ok"] is False
    assert report["pytest_config_filters"]


def test_d05_audit_flags_missing_document(tmp_path):
    report = d05_audit.audit(_tree(tmp_path, docs_missing=("D05_FINAL_AUDIT.md",)))
    assert report["ok"] is False
    assert "docs/D05_FINAL_AUDIT.md" in report["docs_missing"]


def test_d06_current_ci_run_is_never_queried_as_acceptance_evidence(tmp_path, monkeypatch):
    root = _tree(tmp_path)
    monkeypatch.setenv("GITHUB_RUN_ID", "49325578718")
    queried = []

    def info(run_id):
        queried.append(run_id)
        return {"headBranch": d05_audit.BRANCH, "conclusion": "success",
                "headSha": "1721978" + "0" * 33,
                "jobs": [{"name": name, "conclusion": "success"}
                         for name in d05_audit.REQUIRED_JOBS]}

    monkeypatch.setattr(d05_audit, "_ci_run_info", info)
    report = d05_audit.audit(root, check_ci=True)
    assert report["registry_valid"]
    assert report["ci_verified"] is False and not report["ok"]
    assert "49325578718" not in queried
    assert queried == ["123456789"] * len(BASE)
    assert all(not report["ci_check"][f"{task}:49325578718"]["ok"]
               for task in TASKS if task not in BASE)
    assert any("current CI run cannot be historical" in p for p in report["problems"])


def test_d06_historical_ci_evidence_independent_of_current_workflow(tmp_path, monkeypatch):
    root = _tree(tmp_path)
    monkeypatch.setenv("GITHUB_RUN_ID", "999999999")
    queried = []

    def info(run_id):
        queried.append(run_id)
        return {"headBranch": d05_audit.BRANCH, "conclusion": "success",
                "headSha": "1721978" + "0" * 33,
                "jobs": [{"name": name, "conclusion": "success"}
                         for name in (*d05_audit.REQUIRED_JOBS, "windows-smoke", "windows-b06")]}

    monkeypatch.setattr(d05_audit, "_ci_run_info", info)
    report = d05_audit.audit(root, check_ci=True)
    assert report["ci_verified"] is True
    assert set(queried) == {"123456789", "49325578718"}
    assert "999999999" not in queried
    assert all(item["ok"] for item in report["ci_check"].values())
