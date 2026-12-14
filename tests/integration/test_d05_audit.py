"""D05: machine-checkable audit invariants (registry, no skip/xfail, docs)."""
from scripts import d05_audit


def test_d05_audit_has_no_skip_or_missing_docs():
    report = d05_audit.audit()
    assert report["offline_tasks_expected"] == 23
    assert report["missing_tasks"] == []
    assert report["skip_or_xfail"] == []
    assert report["docs_missing"] == []
    # D05 is the only task allowed to be open before its own acceptance.
    assert set(report["open_offline"]) <= {"D05"}


def test_d05_audit_accounts_for_every_offline_task():
    report = d05_audit.audit()
    assert report["accepted_count"] + len(report["open_offline"]) == report["offline_tasks_expected"]
