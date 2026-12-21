from datetime import datetime, timedelta, timezone

from app.audit import AuditLog
from app.evaluator import Evaluator
from app.models import AccessRequest, ChangeRequest, HumanAction, Outcome
from app.service import ApprovalService


class FakeCyberArk:
    def __init__(self, request):
        self.request = request
        self.approve_count = 0
        self.next_request = None
        self.get_count = 0

    def get_request(self, request_id):
        assert request_id in {self.request.id, self.next_request.id if self.next_request else self.request.id}
        self.get_count += 1
        if self.get_count > 1 and self.next_request is not None:
            self.request = self.next_request
            self.next_request = None
        return self.request

    def list_pending(self):
        return [self.request] if self.request.status == "Pending" else []

    def approve(self, request_id, comment):
        self.approve_count += 1
        self.request.status = "Confirmed"


class FakeITSupport:
    def __init__(self, change=None):
        self.change = change

    def get(self, cr_id):
        return self.change


def make_request(reason, safe="App_Safe"):
    start = datetime.now(timezone.utc) + timedelta(minutes=30)
    return AccessRequest("req-1", "alice", safe, "svc_app", reason, start, start + timedelta(hours=1), "Pending")


def make_service(tmp_path, request, change=None):
    evaluator = Evaluator(
        FakeITSupport(change), lambda: datetime.now(timezone.utc), 240,
        frozenset({"root_safe"}), frozenset({"approved"}),
    )
    cyberark = FakeCyberArk(request)
    service = ApprovalService(cyberark, evaluator, AuditLog(str(tmp_path / "audit.jsonl")))
    return service, cyberark


def test_approve_is_applied_only_once(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)

    first, applied_first = service.process(request.id, apply=True)
    second, applied_second = service.process(request.id, apply=True)

    assert first.outcome is Outcome.APPROVE
    assert applied_first is True
    assert second.outcome is Outcome.ESCALATE
    assert applied_second is False
    assert cyberark.approve_count == 1


def test_human_approve_requires_matching_review_and_applies_once(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    review = service.review(request.id)
    fingerprint = review.evidence.snapshot_fingerprint

    decision, applied = service.submit_human_decision(
        request.id, HumanAction.APPROVE, fingerprint, "Đã kiểm tra", "reviewer"
    )

    assert decision.status == "APPROVED"
    assert applied is True
    assert cyberark.approve_count == 1


def test_human_approve_rejects_stale_review(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)

    decision, applied = service.submit_human_decision(
        request.id, HumanAction.APPROVE, "0" * 64, "Đã kiểm tra", "reviewer"
    )

    assert decision.status == "STALE_REVIEW"
    assert applied is False
    assert cyberark.approve_count == 0


def test_human_reject_is_audited_without_upstream_side_effect(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    fingerprint = service.review(request.id).evidence.snapshot_fingerprint

    decision, applied = service.submit_human_decision(
        request.id, HumanAction.REJECT, fingerprint, "Không đủ căn cứ", "reviewer"
    )

    assert decision.status == "HUMAN_REJECTED"
    assert applied is False
    assert cyberark.approve_count == 0
    assert '"event": "human_rejected"' in (tmp_path / "audit.jsonl").read_text()


def test_human_uncertain_approval_can_be_reconciled(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    fingerprint = service.review(request.id).evidence.snapshot_fingerprint

    def failed_approve(request_id, comment):
        raise RuntimeError("response lost")

    cyberark.approve = failed_approve
    decision, applied = service.submit_human_decision(
        request.id, HumanAction.APPROVE, fingerprint, "Đã kiểm tra", "reviewer"
    )
    assert decision.status == "HUMAN_APPROVAL_UNCERTAIN"
    assert not applied

    cyberark.request.status = "Confirmed"
    reconciled, applied = service.reconcile(request.id, "operator")
    assert reconciled.status == "APPROVED"
    assert applied


def test_human_reject_does_not_mask_applied_approval(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    fingerprint = service.review(request.id).evidence.snapshot_fingerprint
    approved, applied = service.process(request.id, apply=True)
    assert applied

    rejected, rejected_applied = service.submit_human_decision(
        request.id, HumanAction.REJECT, fingerprint, "Không đủ căn cứ", "reviewer"
    )
    assert rejected.status == "ALREADY_PROCESSED"
    assert not rejected_applied
    assert cyberark.approve_count == 1


def test_evaluation_exposes_itsupport_evidence(tmp_path):
    request = make_request("Thực hiện golive theo change 123456 để xử lý lỗi timeout nginx")
    change = ChangeRequest("123456", "Approved", request.start - timedelta(minutes=10), request.end + timedelta(minutes=10))
    service, _ = make_service(tmp_path, request, change)
    decision, applied = service.process(request.id, apply=False)
    assert applied is False
    assert decision.evidence.itsupport.retrieval.value == "found"
    assert decision.evidence.itsupport.change_request.id == "123456"


def test_cr_reference_still_requires_specific_reason(tmp_path):
    request = make_request("CR-123456")
    service, cyberark = make_service(tmp_path, request)

    decision, applied = service.process(request.id, apply=True)

    assert decision.outcome is Outcome.ESCALATE
    assert applied is False
    assert cyberark.approve_count == 0


def test_stale_request_is_not_approved(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    latest = AccessRequest(
        request.id, request.requester, request.safe, "different-account", request.reason,
        request.start, request.end, request.status,
    )
    cyberark.next_request = latest
    decision, applied = service.process(request.id, apply=True)
    assert decision.status == "STALE_EVALUATION"
    assert applied is False
    assert cyberark.approve_count == 0


def test_interrupted_approval_is_not_retried(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    audit = service._audit
    decision = service._evaluator.evaluate(request)
    with audit.locked():
        audit.record_locked(decision, "test", False, "approval_started")

    recovered, applied = service.process(request.id, apply=True)

    assert recovered.status == "APPROVAL_UNCERTAIN"
    assert recovered.outcome is Outcome.ESCALATE
    assert applied is False
    assert cyberark.approve_count == 0


def test_confirm_failure_is_uncertain_and_blocks_retry(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)

    def failed_approve(request_id, comment):
        cyberark.approve_count += 1
        raise RuntimeError("response lost after confirm")

    cyberark.approve = failed_approve
    first, applied_first = service.process(request.id, apply=True)
    second, applied_second = service.process(request.id, apply=True)

    assert first.status == "APPROVAL_UNCERTAIN"
    assert first.outcome is Outcome.ESCALATE
    assert not applied_first
    assert second.status == "APPROVAL_UNCERTAIN"
    assert second.outcome is Outcome.ESCALATE
    assert not applied_second
    assert cyberark.approve_count == 1


def test_reconcile_confirmed_clears_uncertain_state(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    original_approve = cyberark.approve

    def failed_after_confirm(request_id, comment):
        original_approve(request_id, comment)
        raise RuntimeError("response lost after confirm")

    cyberark.approve = failed_after_confirm
    decision, applied = service.process(request.id, apply=True)
    assert decision.status == "APPROVAL_UNCERTAIN"
    assert not applied

    reconciled, applied = service.reconcile(request.id, "operator")

    assert reconciled.status == "APPROVED"
    assert applied
    assert service._audit.has_applied(request.id) is True


def test_confirmed_request_is_not_approved(tmp_path):
    pending = make_request("restart service nginx do lỗi timeout port 443")
    request = AccessRequest(
        pending.id, pending.requester, pending.safe, pending.account, pending.reason,
        pending.start, pending.end, "Confirmed",
    )
    service, cyberark = make_service(tmp_path, request)

    decision, applied = service.process(request.id, apply=True)

    assert decision.outcome is Outcome.APPROVE
    assert decision.status == "NO_LONGER_PENDING"
    assert applied is False
    assert cyberark.approve_count == 0
