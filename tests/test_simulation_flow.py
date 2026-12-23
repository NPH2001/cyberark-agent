from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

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
        self.request = replace(self.request, status="Confirmed")

    def reject(self, request_id, comment):
        self.reject_count = getattr(self, "reject_count", 0) + 1
        self.last_reject_comment = comment
        self.request = replace(self.request, status="Rejected")


class FakeITSupport:
    def __init__(self, change=None):
        self.change = change

    def get(self, cr_id):
        return self.change


def make_request(reason, safe="App_Safe"):
    start = datetime.now(UTC) + timedelta(minutes=30)
    return AccessRequest("req-1", "alice", safe, "svc_app", reason, start, start + timedelta(hours=1), "Pending")


def make_service(tmp_path, request, change=None, *, reject_on_cyberark=False):
    evaluator = Evaluator(
        FakeITSupport(change), lambda: datetime.now(UTC), 240,
        frozenset({"root_safe"}), frozenset({"approved"}),
    )
    cyberark = FakeCyberArk(request)
    service = ApprovalService(
        cyberark, evaluator, AuditLog(str(tmp_path / "audit.jsonl")), reject_on_cyberark=reject_on_cyberark
    )
    return service, cyberark


def _approve(service, request, *, changed=None):
    """Human APPROVE on a fresh review; ``changed`` is what CyberArk returns on the re-check."""
    fingerprint = service.review(request.id).evidence.snapshot_fingerprint
    if changed is not None:
        service._cyberark.get_count = 0
        service._cyberark.next_request = changed
    return service.submit_human_decision(request.id, HumanAction.APPROVE, fingerprint, "Đã kiểm tra", "reviewer")


def test_evaluate_never_approves(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)

    decision = service.evaluate(request.id, "sec.op")
    every = service.evaluate_all_pending("sec.op")

    assert decision.outcome is Outcome.APPROVE
    assert [d.outcome for d in every] == [Outcome.APPROVE]
    assert cyberark.approve_count == 0
    assert '"approval_' not in (tmp_path / "audit.jsonl").read_text()


def test_approve_is_applied_only_once(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)

    first, applied_first = _approve(service, request)
    second, applied_second = _approve(service, request)

    assert first.status == "APPROVED"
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

    cyberark.request = replace(cyberark.request, status="Confirmed")
    reconciled, applied = service.reconcile(request.id, "operator")
    assert reconciled.status == "APPROVED"
    assert applied


def test_human_reject_does_not_mask_applied_approval(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    approved, applied = _approve(service, request)
    assert applied
    fingerprint = service.review(request.id).evidence.snapshot_fingerprint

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
    decision = service.evaluate(request.id)
    assert decision.evidence.itsupport.retrieval.value == "found"
    assert decision.evidence.itsupport.change_request.id == "123456"


def test_cr_reference_still_requires_specific_reason(tmp_path):
    request = make_request("CR-123456")
    service, cyberark = make_service(tmp_path, request)

    decision, applied = _approve(service, request)

    assert decision.outcome is Outcome.ESCALATE
    assert decision.status == "HUMAN_APPROVAL_NOT_ALLOWED"
    assert applied is False
    assert cyberark.approve_count == 0


def test_stale_request_is_not_approved(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    latest = AccessRequest(
        request.id, request.requester, request.safe, "different-account", request.reason,
        request.start, request.end, request.status,
    )
    decision, applied = _approve(service, request, changed=latest)
    assert decision.status == "STALE_EVALUATION"
    assert applied is False
    assert cyberark.approve_count == 0


def test_interrupted_approval_is_not_retried(tmp_path):
    # "approval_started" is what the removed auto-approve path wrote: old audit logs keep it.
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    audit = service._audit
    decision = service._evaluator.evaluate(request)
    with audit.locked():
        audit.record_locked(decision, "test", False, "approval_started")

    recovered, applied = _approve(service, request)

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
    first, applied_first = _approve(service, request)
    second, applied_second = _approve(service, request)

    assert first.status == "HUMAN_APPROVAL_UNCERTAIN"
    assert first.outcome is Outcome.ESCALATE
    assert not applied_first
    assert second.status == "APPROVAL_UNCERTAIN"
    assert second.outcome is Outcome.ESCALATE
    assert not applied_second
    assert cyberark.approve_count == 1


def test_reconcile_confirmed_clears_uncertain_state_left_by_old_auto_approve(tmp_path):
    # Old audit logs can end on the removed auto path's "approval_uncertain".
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)
    audit = service._audit
    decision = service._evaluator.evaluate(request)
    with audit.locked():
        audit.record_locked(decision, "test", False, "approval_started")
        audit.record_locked(decision, "test", False, "approval_uncertain")
    cyberark.request = replace(request, status="Confirmed")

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

    decision, applied = _approve(service, request)

    assert decision.outcome is Outcome.ESCALATE
    assert any(check.code == "NOT_PENDING" and not check.passed for check in decision.checks)
    assert applied is False
    assert cyberark.approve_count == 0


def test_another_reviewer_confirms_between_evaluation_and_apply(tmp_path):
    request = make_request("restart service nginx do lỗi timeout port 443")
    service, cyberark = make_service(tmp_path, request)

    decision, applied = _approve(service, request, changed=replace(request, status="Confirmed"))

    assert decision.outcome is Outcome.APPROVE
    assert decision.status == "NO_LONGER_PENDING"
    assert applied is False
    assert cyberark.approve_count == 0


REASON = "restart service nginx do lỗi timeout port 443"


def _reject(service, request):
    fingerprint = service.review(request.id).evidence.snapshot_fingerprint
    return service.submit_human_decision(request.id, HumanAction.REJECT, fingerprint, "Không đủ căn cứ", "reviewer")


def test_reject_on_cyberark_sends_reject_once_and_is_terminal(tmp_path):
    request = make_request(REASON)
    service, cyberark = make_service(tmp_path, request, reject_on_cyberark=True)

    decision, applied = _reject(service, request)
    assert (decision.status, applied) == ("REJECTED", False)
    assert cyberark.reject_count == 1
    assert "Không đủ căn cứ" in cyberark.last_reject_comment
    log = (tmp_path / "audit.jsonl").read_text()
    assert '"event": "human_rejection_started"' in log
    assert '"event": "human_rejection_applied"' in log

    fresh = service.review(request.id).evidence.snapshot_fingerprint
    again, _ = service.submit_human_decision(request.id, HumanAction.REJECT, fresh, "lần 2", "reviewer")
    assert again.status == "ALREADY_PROCESSED"
    assert cyberark.reject_count == 1
    assert _approve(service, request)[1] is False
    assert cyberark.approve_count == 0


def test_reject_disabled_keeps_internal_audit_only(tmp_path):
    request = make_request(REASON)
    service, cyberark = make_service(tmp_path, request, reject_on_cyberark=False)
    decision, _ = _reject(service, request)
    assert decision.status == "HUMAN_REJECTED"
    assert getattr(cyberark, "reject_count", 0) == 0


def _failing_reject(cyberark):
    def boom(request_id, comment):
        cyberark.reject_count = getattr(cyberark, "reject_count", 0) + 1
        raise RuntimeError("response lost")
    cyberark.reject = boom


def test_uncertain_reject_blocks_approve_and_retry(tmp_path):
    request = make_request(REASON)
    service, cyberark = make_service(tmp_path, request, reject_on_cyberark=True)
    _failing_reject(cyberark)

    decision, _ = _reject(service, request)
    assert decision.status == "HUMAN_REJECTION_UNCERTAIN"
    fingerprint = service.review(request.id).evidence.snapshot_fingerprint

    retry, _ = service.submit_human_decision(request.id, HumanAction.REJECT, fingerprint, "lại", "reviewer")
    approve, applied = service.submit_human_decision(request.id, HumanAction.APPROVE, fingerprint, "ok", "reviewer")

    assert retry.status == "HUMAN_REJECTION_UNCERTAIN"
    assert approve.status == "HUMAN_REJECTION_UNCERTAIN" and applied is False
    assert cyberark.reject_count == 1
    assert cyberark.approve_count == 0


@pytest.mark.parametrize(
    ("upstream", "status", "event"),
    [
        ("Rejected", "REJECTED", "human_rejection_reconciled_confirmed"),
        ("Confirmed", "NOT_APPLIED", "human_rejection_reconciled_not_applied"),
        ("Expired", "NOT_APPLIED", "human_rejection_reconciled_not_applied"),
        ("Pending", "HUMAN_REJECTION_UNCERTAIN", "human_rejection_uncertain"),
    ],
)
def test_reconcile_uncertain_reject_only_reads_cyberark(tmp_path, upstream, status, event):
    request = make_request(REASON)
    service, cyberark = make_service(tmp_path, request, reject_on_cyberark=True)
    _failing_reject(cyberark)
    _reject(service, request)
    cyberark.request = replace(cyberark.request, status=upstream)

    reconciled, applied = service.reconcile(request.id, "operator")

    assert (reconciled.status, applied) == (status, False)
    assert cyberark.reject_count == 1
    assert cyberark.approve_count == 0
    last = (tmp_path / "audit.jsonl").read_text().strip().splitlines()[-1]
    assert f'"event": "{event}"' in last
