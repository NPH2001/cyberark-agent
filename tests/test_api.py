"""API: khoá bắt buộc, danh sách pending, đọc nhật ký, tên người bấm vào audit."""
import json
from dataclasses import replace
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.ai_review_feedback import AIReviewFeedbackStore
from app.audit import AuditLog
from app.config import Settings
from app.main import (
    _itsupport_evidence,
    _pending_out,
    app,
    get_ai_review_feedback_store,
    get_service,
    get_settings,
)
from app.models import (
    AccessRequest,
    ChangeRequest,
    Decision,
    HumanAction,
    ITSupportEvidence,
    Outcome,
    RetrievalState,
)

KEY = "k" * 24
BATCH_KEY = "b" * 24
REASON_KEY = "r" * 24
HEADERS = {"X-API-Key": KEY}


class FakeService:
    def __init__(self):
        self.calls = []

    def list_pending(self):
        t = datetime(2026, 11, 27, 1, 0, tzinfo=UTC)
        return [AccessRequest("7", "alice", "App_Safe", "svc", "CR-1", t, t, "Pending")]

    def evaluate(self, request_id, actor=""):
        self.calls.append((request_id, actor))
        return Decision(request_id, Outcome.ESCALATE)

    def evaluate_all_pending(self, actor=""):
        self.calls.append(("all", actor))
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
    feedback = AIReviewFeedbackStore(str(tmp_path / "ai-feedback.db"))
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_service] = lambda: svc
    app.dependency_overrides[get_ai_review_feedback_store] = lambda: feedback
    c = TestClient(app)
    c.svc, c.settings, c.feedback = svc, settings, feedback
    yield c
    app.dependency_overrides.clear()


def test_health_is_open(client):
    assert client.get("/health").status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/capabilities"), ("GET", "/requests/pending"), ("GET", "/decisions"),
     ("GET", "/requests/1/review"), ("POST", "/requests/1/evaluate"),
     ("POST", "/requests/1/reconcile"), ("POST", "/requests/process-pending")],
)
def test_other_routes_need_the_key(client, method, path):
    assert client.request(method, path).status_code == 401
    assert client.request(method, path, headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.svc.calls == []


def test_capabilities_never_offers_batch_apply(client):
    response = client.get("/capabilities", headers={**HEADERS, "X-Batch-Admin-Key": BATCH_KEY})
    assert response.status_code == 200
    assert response.json()["batch_apply_enabled"] is False  # still sent for older BFFs
    assert client.svc.calls == []


@pytest.mark.parametrize(
    ("environment", "key", "supplied", "ready"),
    [
        ("production", "", "", False),
        ("production", "change-me", "change-me", False),
        ("production", REASON_KEY, "", False),
        ("production", REASON_KEY, "mismatch", False),
        ("production", REASON_KEY, REASON_KEY, True),
        ("simulation", "", "", True),
    ],
)
def test_capabilities_offer_reason_knowledge_only_when_mutations_would_work(
    client, environment, key, supplied, ready
):
    settings = replace(
        client.settings, environment=environment, reason_knowledge_admin_api_key=key
    )
    app.dependency_overrides[get_settings] = lambda: settings
    response = client.get("/capabilities", headers={**HEADERS, "X-Reason-Admin-Key": supplied})
    assert response.status_code == 200
    assert response.json()["reason_knowledge_enabled"] is ready
    assert client.svc.calls == []


def test_pending_lists_requests(client):
    body = client.get("/requests/pending", headers=HEADERS).json()
    assert body[0]["request_id"] == "7" and body[0]["safe"] == "App_Safe"
    assert body[0]["operation"] == ""
    assert body[0]["confirmation_count"] is None


def test_public_rich_fields_use_frontend_names():
    request = AccessRequest(
        "7", "alice", "App_Safe", "svc", "reason", datetime.now(UTC),
        datetime.now(UTC), "Pending", requester_full_name="Alice Example", policy_id="P-1",
    )
    pending = _pending_out(request).dict()
    assert pending["full_name"] == "Alice Example"
    assert pending["policy"] == "P-1"
    assert "requester_full_name" not in pending and "policy_id" not in pending


def test_change_request_approvals_are_allowlisted_strings():
    change = ChangeRequest(
        "cr-1", "Approved", datetime.now(UTC), datetime.now(UTC),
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
    assert client.svc.calls == [("7", "unverified:sec.opfakeline")]


def test_evaluate_never_applies_and_points_to_human_decision(client):
    response = client.post("/requests/7/evaluate?dry_run=false", headers=HEADERS)
    assert response.status_code == 410
    assert "human-decision" in response.json()["detail"]
    assert client.svc.calls == []  # nothing evaluated, nothing audited, no Confirm
    assert client.post("/requests/7/evaluate?dry_run=true", headers=HEADERS).status_code == 200
    assert client.svc.calls == [("7", "unverified:unknown")]


def test_batch_dry_run_does_not_need_batch_admin_key(client):
    response = client.post("/requests/process-pending?dry_run=true", headers=HEADERS)
    assert response.status_code == 200
    assert client.svc.calls == [("all", "unverified:unknown")]


def test_batch_apply_is_gone_and_points_to_human_decision(client):
    response = client.post(
        "/requests/process-pending?dry_run=false",
        headers={**HEADERS, "X-Batch-Admin-Key": BATCH_KEY},
    )
    assert response.status_code == 410
    assert "human-decision" in response.json()["detail"]
    assert client.svc.calls == []  # nothing evaluated, nothing audited, no Confirm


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
            t = datetime(2026, 11, 27, tzinfo=UTC)
            return AccessRequest(rid, "a", "s", "", "", t, t, "Pending")

    path = tmp_path / "a.jsonl"
    ApprovalService(Cyberark(), Evaluator(), AuditLog(str(path))).evaluate("9", "sec.op")
    assert json.loads(path.read_text(encoding="utf-8"))["actor"] == "sec.op via ai-approver"
    assert json.loads(path.read_text(encoding="utf-8"))["actor_verified"] is False


@pytest.mark.parametrize("enabled", [False, True])
def test_capabilities_report_whether_reject_reaches_cyberark(client, enabled):
    settings = replace(client.settings, cyberark_reject_enabled=enabled)
    app.dependency_overrides[get_settings] = lambda: settings
    response = client.get("/capabilities", headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["reject_enabled"] is enabled


FP = "ab" * 32


def _ai_feedback(client, rid="7", actor="alice", **body):
    payload = {"snapshot_fingerprint": FP, "ai_verdict": "meets_requirements", "feedback": "correct", **body}
    return client.post(f"/requests/{rid}/ai-review-feedback", json=payload, headers={**HEADERS, "X-Actor": actor})


def test_ai_review_feedback_is_stored_once_per_reviewed_snapshot_and_actor(client):
    first = _ai_feedback(client)
    assert first.status_code == 201
    assert first.json()["actor"] == "unverified:alice"
    assert first.json()["snapshot_fingerprint"] == FP
    assert _ai_feedback(client).status_code == 409
    assert _ai_feedback(client, actor="bob").status_code == 201
    assert _ai_feedback(client, snapshot_fingerprint="cd" * 32).status_code == 201

    page = client.get("/ai-review-feedback", params={"request_id": "7", "limit": 2}, headers=HEADERS).json()
    assert page["total"] == 3
    assert len(page["items"]) == 2
    assert client.get("/ai-review-feedback", params={"request_id": "8"}, headers=HEADERS).json()["total"] == 0
    assert client.svc.calls == []  # advisory only: the approval service is never touched


@pytest.mark.parametrize(
    "body",
    [
        {"feedback": "incorrect"},
        {"feedback": "incorrect", "comment": "   "},
        {"feedback": "maybe"},
        {"ai_verdict": "approve"},
        {"snapshot_fingerprint": "z" * 64},
        {"snapshot_fingerprint": "a" * 63},
    ],
)
def test_ai_review_feedback_validates_input(client, body):
    assert _ai_feedback(client, **body).status_code == 422


def test_ai_review_feedback_incorrect_needs_and_keeps_comment(client):
    response = _ai_feedback(client, feedback="incorrect", comment="  CR không khớp  ")
    assert response.status_code == 201
    assert response.json()["comment"] == "CR không khớp"


def test_ai_review_feedback_unavailable_store_fails_closed(client, tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    broken = AIReviewFeedbackStore(str(blocker / "feedback.db"))
    app.dependency_overrides[get_ai_review_feedback_store] = lambda: broken
    assert _ai_feedback(client).status_code == 503
    assert client.get("/ai-review-feedback", headers=HEADERS).status_code == 503
    assert client.get("/capabilities", headers=HEADERS).json()["ai_review_feedback_enabled"] is False


def test_ai_review_feedback_routes_need_the_key(client):
    assert client.post("/requests/7/ai-review-feedback", json={}).status_code == 401
    assert client.get("/ai-review-feedback").status_code == 401
