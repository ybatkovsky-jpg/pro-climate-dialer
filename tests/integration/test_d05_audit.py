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
    assert report["ok"] is True, report
    assert report["accepted_count"] == 23
    assert report["open_offline"] == [] and report["problems"] == []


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
