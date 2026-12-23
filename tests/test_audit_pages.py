import json

import pytest

from app.audit import AuditLog
from app.models import Decision, Outcome


def test_history_keeps_uncertain_status_for_display(tmp_path):
    audit = AuditLog(str(tmp_path / "audit.jsonl"))
    decision = Decision("demo", Outcome.ESCALATE, status="HUMAN_APPROVAL_UNCERTAIN")
    audit.record(decision, "demo-user", False, "human_approval_uncertain")
    rows, total = audit.read(1, 0)
    assert total == 1
    assert rows[0]["status"] == "HUMAN_APPROVAL_UNCERTAIN"
    assert rows[0]["applied"] is False


def test_history_pages_include_legacy_records_and_ignore_blank_lines(tmp_path):
    path = tmp_path / "audit.jsonl"
    rows = [{"request_id": str(n)} for n in range(7)]
    path.write_text("\n \n".join(map(json.dumps, rows)), encoding="utf-8")
    audit = AuditLog(str(path))
    assert audit.read(3, 2) == ([rows[4], rows[3], rows[2]], 7)
    assert audit.read(3, 6) == ([rows[0]], 7)
    assert audit.read(3, 10**30) == ([], 7)


def test_history_validates_records_outside_requested_page(tmp_path):
    path = tmp_path / "audit.jsonl"
    path.write_text('[]\n{"request_id": "recent"}\n', encoding="utf-8")
    with pytest.raises(RuntimeError, match="audit log unavailable"):
        AuditLog(str(path)).read(1, 0)
