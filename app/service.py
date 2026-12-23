import logging

from app.audit import AuditLog
from app.evaluator import Evaluator
from app.models import AccessRequest, CheckResult, Decision, HumanAction, Outcome
from app.ports import CyberArkPort

LOGGER = logging.getLogger(__name__)

#: CyberArk request fields an approval depends on; a change in any of them makes an earlier
#: evaluation stale (here and in the auto-review queue).
APPROVAL_FIELDS = (
    "id", "requester", "safe", "account", "reason", "start", "end",
    "status", "target_address", "operation", "access_type", "platform", "policy_id",
)


class ApprovalService:
    """Điều phối: lấy request -> đánh giá -> ghi audit.

    Chỉ ``submit_human_decision`` gọi Confirm/Reject trên CyberArk, gắn với snapshot người duyệt
    đã xem. Luồng tự động duyệt (``process(apply=True)``) đã gỡ: ``evaluate`` và
    ``evaluate_all_pending`` chỉ đánh giá thử.
    """

    @staticmethod
    def _approval_snapshot_matches(expected: AccessRequest, latest: AccessRequest) -> bool:
        """Reject approval when approval-relevant CyberArk data changed after evaluation."""
        return all(getattr(expected, field) == getattr(latest, field) for field in APPROVAL_FIELDS)

    def __init__(
        self,
        cyberark: CyberArkPort,
        evaluator: Evaluator,
        audit: AuditLog,
        actor: str = "ai-approver",
        *,
        reject_on_cyberark: bool = False,
    ):
        self._cyberark = cyberark
        self._evaluator = evaluator
        self._audit = audit
        self._actor = actor
        self._reject_on_cyberark = reject_on_cyberark

    def list_pending(self) -> list[AccessRequest]:
        return self._cyberark.list_pending()

    def get_request(self, request_id: str) -> AccessRequest:
        """Đọc một request trên CyberArk; không đánh giá, không ghi audit."""
        return self._cyberark.get_request(request_id)

    def review(self, request_id: str) -> Decision:
        """Build a read-only review snapshot without writing an audit entry."""
        return self._evaluator.evaluate(self._cyberark.get_request(request_id))

    def evaluate(self, request_id: str, actor: str = "") -> Decision:
        """Đánh giá thử một request và ghi audit; không bao giờ gọi Confirm."""
        return self._evaluate_and_record(self._cyberark.get_request(request_id), actor)

    def submit_human_decision(
        self,
        request_id: str,
        action: HumanAction,
        snapshot_fingerprint: str,
        reviewer_reason: str,
        actor: str = "",
    ) -> tuple[Decision, bool]:
        """Apply an explicit human decision against a fresh server-side review."""
        if not snapshot_fingerprint or len(snapshot_fingerprint) != 64:
            raise ValueError("snapshot_fingerprint is required")
        if action is HumanAction.REJECT and not reviewer_reason.strip():
            raise ValueError("reviewer_reason is required for rejection")

        req = self._cyberark.get_request(request_id)
        decision = self._evaluator.evaluate(req)
        if not decision.evidence or decision.evidence.snapshot_fingerprint != snapshot_fingerprint:
            decision.status = "STALE_REVIEW"
            return decision, False
        decision.action = action
        decision.reviewer_reason = reviewer_reason.strip()[:1000] or None
        audit_actor = f"{actor} via {self._actor}" if actor else self._actor

        if action is HumanAction.REJECT:
            with self._audit.locked():
                if self._audit.has_rejected_locked(req.id) or self._audit.has_terminal_human_decision_locked(req.id):
                    decision.status = "ALREADY_PROCESSED"
                    return decision, False
                if self._audit.has_applied_locked(req.id):
                    decision.status = "ALREADY_PROCESSED"
                    return decision, False
                if self._audit.has_unresolved_approval_locked(req.id):
                    decision.status = "APPROVAL_UNCERTAIN"
                    decision.outcome = Outcome.ESCALATE
                    return decision, False
                if self._audit.has_unresolved_rejection_locked(req.id):
                    decision.status = "HUMAN_REJECTION_UNCERTAIN"
                    decision.outcome = Outcome.ESCALATE
                    return decision, False
                latest = self._cyberark.get_request(req.id)
                if latest.status.lower() != "pending":
                    decision.status = "NO_LONGER_PENDING"
                    return decision, False
                if not self._approval_snapshot_matches(req, latest):
                    decision.status = "STALE_EVALUATION"
                    return decision, False
                if not self._reject_on_cyberark:
                    decision.status = "HUMAN_REJECTED"
                    self._audit.record_locked(decision, audit_actor, False, "human_rejected")
                    return decision, False
                return self._reject_locked(decision, req.id, audit_actor)
            return decision, False

        if decision.outcome is not Outcome.APPROVE:
            decision.status = "HUMAN_APPROVAL_NOT_ALLOWED"
            self._audit.record(decision, audit_actor, False, "human_approval_denied")
            return decision, False

        with self._audit.locked():
            if self._audit.has_terminal_human_decision_locked(req.id):
                decision.status = "ALREADY_PROCESSED"
                return decision, False
            if self._audit.has_applied_locked(req.id):
                decision.status = "ALREADY_PROCESSED"
                return decision, False
            if self._audit.has_unresolved_approval_locked(req.id):
                decision.status = "APPROVAL_UNCERTAIN"
                decision.outcome = Outcome.ESCALATE
                return decision, False
            if self._audit.has_unresolved_rejection_locked(req.id):
                decision.status = "HUMAN_REJECTION_UNCERTAIN"
                decision.outcome = Outcome.ESCALATE
                return decision, False
            latest = self._cyberark.get_request(req.id)
            if latest.status.lower() != "pending":
                decision.status = "NO_LONGER_PENDING"
                return decision, False
            if not self._approval_snapshot_matches(req, latest):
                decision.status = "STALE_EVALUATION"
                return decision, False
            # Re-evaluate every deterministic dependency while holding the
            # operation lock. This refreshes ITSupport evidence immediately
            # before the side effect, not just CyberArk request fields.
            latest_decision = self._evaluator.evaluate(latest)
            if not latest_decision.evidence or latest_decision.evidence.snapshot_fingerprint != snapshot_fingerprint:
                latest_decision.action = action
                latest_decision.reviewer_reason = decision.reviewer_reason
                latest_decision.status = "STALE_EVALUATION"
                return latest_decision, False
            if latest_decision.outcome is not Outcome.APPROVE:
                latest_decision.action = action
                latest_decision.reviewer_reason = decision.reviewer_reason
                latest_decision.status = "HUMAN_APPROVAL_NOT_ALLOWED"
                return latest_decision, False
            decision = latest_decision
            decision.action = action
            decision.reviewer_reason = reviewer_reason.strip()[:1000] or None
            decision.status = "HUMAN_APPROVAL_STARTED"
            self._audit.record_locked(decision, audit_actor, False, "human_approval_started")
            try:
                self._cyberark.approve(req.id, "Human-approved: reviewer decision recorded")
            except Exception:
                LOGGER.exception("Human CyberArk approval failed request_id=%s", req.id)
                decision.status = "HUMAN_APPROVAL_UNCERTAIN"
                decision.outcome = Outcome.ESCALATE
                self._audit.record_locked(decision, audit_actor, False, "human_approval_uncertain")
                return decision, False
            decision.status = "APPROVED"
            self._audit.record_locked(decision, audit_actor, True, "human_approval_applied")
            return decision, True

    def _reject_locked(self, decision: Decision, request_id: str, audit_actor: str) -> tuple[Decision, bool]:
        """Send Reject to CyberArk while the caller owns the audit lock; never retried."""
        decision.status = "HUMAN_REJECTION_STARTED"
        self._audit.record_locked(decision, audit_actor, False, "human_rejection_started")
        try:
            self._cyberark.reject(request_id, f"Rejected by reviewer: {decision.reviewer_reason}")
        except Exception:
            LOGGER.exception("CyberArk rejection failed request_id=%s", request_id)
            decision.status = "HUMAN_REJECTION_UNCERTAIN"
            self._audit.record_locked(decision, audit_actor, False, "human_rejection_uncertain")
            return decision, False
        decision.status = "REJECTED"
        self._audit.record_locked(decision, audit_actor, False, "human_rejection_applied")
        return decision, False

    def evaluate_all_pending(self, actor: str = "") -> list[Decision]:
        """Đánh giá thử mọi request pending; lỗi một request không che kết quả các request khác."""
        results: list[Decision] = []
        for request in self._cyberark.list_pending():
            try:
                results.append(self._evaluate_and_record(request, actor))
            except Exception as exc:
                LOGGER.exception("Batch request processing failed request_id=%s", request.id)
                decision = Decision(request.id, Outcome.ESCALATE)
                decision.status = "PROCESSING_FAILED"
                decision.checks.append(
                    CheckResult(
                        "system", False, f"không xử lý được request: {type(exc).__name__}",
                        source="system", code="PROCESSING_ERROR",
                    )
                )
                results.append(decision)
        return results

    def reconcile(self, request_id: str, actor: str = "") -> tuple[Decision, bool]:
        """Reconcile an uncertain approval without performing a new approval."""
        audit_actor = f"{actor} via {self._actor}" if actor else self._actor
        with self._audit.locked():
            state = self._audit._operation_state_locked(request_id)
            req = self._cyberark.get_request(request_id)
            decision = Decision(request_id, Outcome.ESCALATE, status="APPROVAL_UNCERTAIN")
            if state in {"human_rejection_started", "human_rejection_uncertain"}:
                return self._reconcile_rejection_locked(decision, req.status.lower(), audit_actor)
            human_state = state in {"human_approval_started", "human_approval_uncertain"}
            auto_state = state in {"approval_started", "approval_uncertain"}
            if not (human_state or auto_state):
                decision.status = "NO_RECONCILIATION_REQUIRED"
                return decision, False
            if req.status.lower() in {"confirmed", "approved"}:
                decision.status = "APPROVED"
                event = "human_approval_reconciled_confirmed" if human_state else "approval_reconciled_confirmed"
                self._audit.record_locked(decision, audit_actor, True, event)
                return decision, True
            if req.status.lower() in {"rejected", "expired", "cancelled"}:
                decision.status = "NOT_APPLIED"
                event = "human_approval_reconciled_not_applied" if human_state else "approval_reconciled_not_applied"
                self._audit.record_locked(decision, audit_actor, False, event)
                return decision, False
            event = "human_approval_uncertain" if human_state else "approval_uncertain"
            self._audit.record_locked(decision, audit_actor, False, event)
            return decision, False

    def _reconcile_rejection_locked(
        self, decision: Decision, cyberark_status: str, audit_actor: str
    ) -> tuple[Decision, bool]:
        """Read whether an uncertain Reject took effect; sends nothing to CyberArk."""
        if cyberark_status == "rejected":
            decision.status = "REJECTED"
            self._audit.record_locked(decision, audit_actor, False, "human_rejection_reconciled_confirmed")
        elif cyberark_status in {"confirmed", "approved", "expired", "cancelled"}:
            decision.status = "NOT_APPLIED"
            self._audit.record_locked(decision, audit_actor, False, "human_rejection_reconciled_not_applied")
        else:
            decision.status = "HUMAN_REJECTION_UNCERTAIN"
            self._audit.record_locked(decision, audit_actor, False, "human_rejection_uncertain")
        return decision, False

    def _evaluate_and_record(self, req: AccessRequest, actor: str = "") -> Decision:
        decision = self._evaluator.evaluate(req)
        self._audit.record(decision, f"{actor} via {self._actor}" if actor else self._actor, False)
        return decision
