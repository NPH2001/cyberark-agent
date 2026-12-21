import logging

from app.audit import AuditLog
from app.evaluator import Evaluator
from app.models import AccessRequest, CheckResult, Decision, HumanAction, Outcome
from app.ports import CyberArkPort


LOGGER = logging.getLogger(__name__)


class ApprovalService:
    """Điều phối: lấy request -> đánh giá -> (tuỳ chọn) approve -> ghi audit."""

    @staticmethod
    def _approval_snapshot_matches(expected: AccessRequest, latest: AccessRequest) -> bool:
        """Reject approval when approval-relevant CyberArk data changed after evaluation."""
        fields = (
            "id", "requester", "safe", "account", "reason", "start", "end",
            "status", "target_address", "operation", "access_type", "platform", "policy_id",
        )
        return all(getattr(expected, field) == getattr(latest, field) for field in fields)

    def __init__(self, cyberark: CyberArkPort, evaluator: Evaluator, audit: AuditLog, actor: str = "ai-approver"):
        self._cyberark = cyberark
        self._evaluator = evaluator
        self._audit = audit
        self._actor = actor

    def list_pending(self) -> list[AccessRequest]:
        return self._cyberark.list_pending()

    def review(self, request_id: str) -> Decision:
        """Build a read-only review snapshot without writing an audit entry."""
        return self._evaluator.evaluate(self._cyberark.get_request(request_id))

    def process(self, request_id: str, apply: bool, actor: str = "") -> tuple[Decision, bool]:
        return self._handle(self._cyberark.get_request(request_id), apply, actor)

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
                latest = self._cyberark.get_request(req.id)
                if latest.status.lower() != "pending":
                    decision.status = "NO_LONGER_PENDING"
                    return decision, False
                if not self._approval_snapshot_matches(req, latest):
                    decision.status = "STALE_EVALUATION"
                    return decision, False
                decision.status = "HUMAN_REJECTED"
                self._audit.record_locked(decision, audit_actor, False, "human_rejected")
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

    def process_all_pending(self, apply: bool, actor: str = "") -> list[tuple[Decision, bool]]:
        results: list[tuple[Decision, bool]] = []
        for request in self._cyberark.list_pending():
            try:
                results.append(self._handle(request, apply, actor))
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
                results.append((decision, False))
        return results

    def reconcile(self, request_id: str, actor: str = "") -> tuple[Decision, bool]:
        """Reconcile an uncertain approval without performing a new approval."""
        audit_actor = f"{actor} via {self._actor}" if actor else self._actor
        with self._audit.locked():
            state = self._audit._operation_state_locked(request_id)
            req = self._cyberark.get_request(request_id)
            decision = Decision(request_id, Outcome.ESCALATE, status="APPROVAL_UNCERTAIN")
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

    def _handle(self, req: AccessRequest, apply: bool, actor: str = "") -> tuple[Decision, bool]:
        decision = self._evaluator.evaluate(req)
        applied = False
        audit_actor = f"{actor} via {self._actor}" if actor else self._actor
        if apply and decision.outcome is Outcome.APPROVE:
            # A filesystem lock protects the operation across worker processes.
            # The durable audit marker also survives process restarts.
            with self._audit.locked():
                if self._audit.has_terminal_human_decision_locked(req.id):
                    decision.status = "ALREADY_PROCESSED"
                elif self._audit.has_applied_locked(req.id):
                    decision.status = "ALREADY_PROCESSED"
                elif self._audit.has_unresolved_approval_locked(req.id):
                    decision.status = "APPROVAL_UNCERTAIN"
                    decision.outcome = Outcome.ESCALATE
                    self._audit.record_locked(decision, audit_actor, False, "approval_recovery_required")
                else:
                    # Re-fetch immediately before the side effect so a request
                    # handled by another operator is not approved from a stale snapshot.
                    latest = self._cyberark.get_request(req.id)
                    if latest.status.lower() != "pending":
                        decision.status = "NO_LONGER_PENDING"
                    elif not self._approval_snapshot_matches(req, latest):
                        decision.status = "STALE_EVALUATION"
                    else:
                        self._audit.record_locked(decision, audit_actor, False, "approval_started")
                        try:
                            self._cyberark.approve(
                                req.id, "Auto-approved: đạt kiểm tra điều kiện, lý do và CR"
                            )
                        except Exception:
                            LOGGER.exception("CyberArk approval failed request_id=%s", req.id)
                            decision.status = "APPROVAL_UNCERTAIN"
                            decision.outcome = Outcome.ESCALATE
                            self._audit.record_locked(decision, audit_actor, False, "approval_uncertain")
                            return decision, False
                        decision.status = "APPROVED"
                        applied = True
                        self._audit.record_locked(decision, audit_actor, True, "approval_applied")
        else:
            self._audit.record(decision, audit_actor, False)
        return decision, applied
