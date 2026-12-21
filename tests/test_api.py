"""API: khoá bắt buộc, danh sách pending, đọc nhật ký, tên người bấm vào audit."""
import json
from dataclasses import replace
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.audit import AuditLog
from app.config import Settings
from app.main import _itsupport_evidence, _pending_out, app, get_service, get_settings
from app.models import AccessRequest, ChangeRequest, Decision, HumanAction, ITSupportEvidence, Outcome, RetrievalState

KEY = "k" * 24
BATCH_KEY = "b" * 24
HEADERS = {"X-API-Key": KEY}


class FakeService:
    def __init__(self):
        self.calls = []

    def list_pending(self):
        t = datetime(2026, 11, 27, 1, 0, tzinfo=timezone.utc)
        return [AccessRequest("7", "alice", "App_Safe", "svc", "CR-1", t, t, "Pending")]

    def process(self, request_id, apply, actor=""):
        self.calls.append((request_id, apply, actor))
        return Decision(request_id, Outcome.ESCALATE), False

    def process_all_pending(self, apply, actor=""):
        self.calls.append(("all", apply, actor))
        return []

    def review(self, request_id):
        self.calls.append(("review", request_id))
        return Decision(request_id, Outcome.ESCALATE)

    def submit_human_decision(self, request_id, action, snapshot_fingerprint, reviewer_reason, actor=""):
        self.calls.append(("human", request_id, action, snapshot_fingerprint, reviewer_reason, actor))
        decision = Decision(request_id, Outcome.APPROVE, action=action, reviewer_reason=reviewer_reason)
        decision.status = "HUMAN_REJECTED" if action is HumanAction.REJECT else "APPROVED"
        return decision, action is HumanAction.APPROVE


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        "https://pvwa", "u", "p", "https://its", "t", ZoneInfo("Asia/Ho_Chi_Minh"),
        240, frozenset(), frozenset(), str(tmp_path / "audit.jsonl"), KEY,
        reason_knowledge_path=str(tmp_path / "reason-knowledge.db"),
        reason_knowledge_audit_path=str(tmp_path / "reason-knowledge.audit.jsonl"),
    )
    svc = FakeService()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_service] = lambda: svc
    c = TestClient(app)
    c.svc, c.settings = svc, settings
    yield c
    app.dependency_overrides.clear()


def test_health_is_open(client):
    assert client.get("/health").status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/requests/pending"), ("GET", "/decisions"),
     ("GET", "/requests/1/review"), ("POST", "/requests/1/evaluate"),
     ("POST", "/requests/1/reconcile"), ("POST", "/requests/process-pending")],
)
def test_other_routes_need_the_key(client, method, path):
    assert client.request(method, path).status_code == 401
    assert client.request(method, path, headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.svc.calls == []


def test_pending_lists_requests(client):
    body = client.get("/requests/pending", headers=HEADERS).json()
    assert body[0]["request_id"] == "7" and body[0]["safe"] == "App_Safe"
    assert body[0]["operation"] == ""
    assert body[0]["confirmation_count"] is None


def test_public_rich_fields_use_frontend_names():
    request = AccessRequest(
        "7", "alice", "App_Safe", "svc", "reason", datetime.now(timezone.utc),
        datetime.now(timezone.utc), "Pending", requester_full_name="Alice Example", policy_id="P-1",
    )
    pending = _pending_out(request).dict()
    assert pending["full_name"] == "Alice Example"
    assert pending["policy"] == "P-1"
    assert "requester_full_name" not in pending and "policy_id" not in pending


def test_change_request_approvals_are_allowlisted_strings():
    change = ChangeRequest(
        "cr-1", "Approved", datetime.now(timezone.utc), datetime.now(timezone.utc),
        approvals=({"role": "owner"}, {"status": "approved"}),
    )
    evidence = _itsupport_evidence(ITSupportEvidence("cr-1", RetrievalState.FOUND, change))
    assert evidence.change_request.approvals == ["owner", "approved"]


def test_review_is_read_only_and_returns_legacy_shape(client):
    body = client.get("/requests/7/review", headers=HEADERS).json()
    assert body["request_id"] == "7"
    assert body["outcome"] == "ESCALATE"
    assert body["applied"] is False
    assert client.svc.calls == [("review", "7")]


def test_evaluate_passes_a_clean_actor_and_stays_dry_by_default(client):
    client.post("/requests/7/evaluate", headers={**HEADERS, "X-Actor": "sec.op\nfake line"})
    assert client.svc.calls == [("7", False, "unverified:sec.opfakeline")]


def test_real_run_only_when_dry_run_false(client):
    client.post("/requests/7/evaluate?dry_run=false", headers=HEADERS)
    assert client.svc.calls == [("7", True, "")]


def test_batch_dry_run_does_not_need_batch_admin_key(client):
    response = client.post("/requests/process-pending?dry_run=true", headers=HEADERS)
    assert response.status_code == 200
    assert client.svc.calls == [("all", False, "")]


def test_batch_apply_is_disabled_by_default(client):
    response = client.post("/requests/process-pending?dry_run=false", headers=HEADERS)
    assert response.status_code == 403
    assert client.svc.calls == []


def test_batch_apply_requires_separate_admin_key(client):
    client.settings = replace(
        client.settings,
        batch_apply_enabled=True,
        batch_apply_admin_api_key=BATCH_KEY,
    )
    app.dependency_overrides[get_settings] = lambda: client.settings

    assert client.post("/requests/process-pending?dry_run=false", headers=HEADERS).status_code == 403
    response = client.post(
        "/requests/process-pending?dry_run=false",
        headers={**HEADERS, "X-Batch-Admin-Key": BATCH_KEY},
    )
    assert response.status_code == 200
    assert client.svc.calls == [("all", True, "")]


def test_batch_apply_fails_closed_when_admin_key_is_placeholder(client):
    client.settings = replace(
        client.settings,
        batch_apply_enabled=True,
        batch_apply_admin_api_key="change-me",
    )
    app.dependency_overrides[get_settings] = lambda: client.settings
    response = client.post(
        "/requests/process-pending?dry_run=false",
        headers={**HEADERS, "X-Batch-Admin-Key": "change-me"},
    )
    assert response.status_code == 503
    assert client.svc.calls == []


def test_human_decision_passes_action_and_snapshot(client):
    response = client.post(
        "/requests/7/human-decision",
        headers={**HEADERS, "X-Actor": "reviewer"},
        json={"action": "REJECT", "snapshot_fingerprint": "a" * 64, "comment": "Không đủ bằng chứng"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "HUMAN_REJECTED"
    assert client.svc.calls == [
        ("human", "7", HumanAction.REJECT, "a" * 64, "Không đủ bằng chứng", "unverified:reviewer")
    ]


def test_human_rejection_requires_comment(client):
    response = client.post(
        "/requests/7/human-decision",
        headers=HEADERS,
        json={"action": "REJECT", "snapshot_fingerprint": "a" * 64},
    )
    assert response.status_code == 422
    assert client.svc.calls == []


def test_decisions_newest_first_with_paging(client):
    log = AuditLog(client.settings.audit_log_path)
    for i in range(3):
        log.record(Decision(str(i), Outcome.APPROVE), "ai-approver", False)
    body = client.get("/decisions?limit=2&offset=1", headers=HEADERS).json()
    assert body["total"] == 3
    assert [e["request_id"] for e in body["items"]] == ["1", "0"]


def test_decisions_empty_before_the_first_one(client):
    assert client.get("/decisions", headers=HEADERS).json() == {"total": 0, "items": []}


def test_decisions_returns_service_unavailable_for_unreadable_audit(client):
    from pathlib import Path

    Path(client.settings.audit_log_path).write_text("not-json\n", encoding="utf-8")
    response = client.get("/decisions", headers=HEADERS)
    assert response.status_code == 503
    assert response.json() == {"detail": "audit log unavailable"}


@pytest.mark.parametrize("payload", ['"not-an-object"\n', "[]\n", "123\n"])
def test_decisions_rejects_non_object_audit_entries(client, payload):
    from pathlib import Path

    Path(client.settings.audit_log_path).write_text(payload, encoding="utf-8")
    response = client.get("/decisions", headers=HEADERS)
    assert response.status_code == 503
    assert response.json() == {"detail": "audit log unavailable"}


def test_feedback_rejects_oversized_reason_id(client):
    response = client.post(
        "/reason-knowledge/feedback",
        headers=HEADERS,
        json={
            "reason_text": "Restart nginx because port 443 timed out",
            "feedback": "correct",
            "reason_id": "r" * 201,
        },
    )
    assert response.status_code == 422


def test_feedback_history_rejects_malformed_entries(client):
    from pathlib import Path

    audit_path = Path(client.settings.audit_log_path).with_name("reason-feedback.jsonl")
    client.settings = replace(client.settings, reason_knowledge_audit_path=str(audit_path))
    app.dependency_overrides[get_settings] = lambda: client.settings
    app.state._state.pop("reason_knowledge_store", None)
    audit_path.write_text(
        '{"event":"reason_feedback","id":"rf-1","reason_text":"missing fields"}\n',
        encoding="utf-8",
    )
    response = client.get("/reason-knowledge/feedback", headers=HEADERS)
    assert response.status_code == 503
    assert response.json() == {"detail": "reason feedback store unavailable"}


def test_audit_names_the_person_who_clicked(tmp_path):
    from app.service import ApprovalService

    class Evaluator:
        def evaluate(self, req):
            return Decision(req.id, Outcome.ESCALATE)

    class Cyberark:
        def get_request(self, rid):
            t = datetime(2026, 11, 27, tzinfo=timezone.utc)
            return AccessRequest(rid, "a", "s", "", "", t, t, "Pending")

    path = tmp_path / "a.jsonl"
    ApprovalService(Cyberark(), Evaluator(), AuditLog(str(path))).process("9", False, "sec.op")
    assert json.loads(path.read_text(encoding="utf-8"))["actor"] == "sec.op via ai-approver"
    assert json.loads(path.read_text(encoding="utf-8"))["actor_verified"] is False
