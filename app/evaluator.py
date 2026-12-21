"""Bước 4: tổng hợp các check thành quyết định. Fail closed."""
import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime

from app.ai_review import AIReviewer, DisabledAIReviewer
from app.checks.change_request import check_change_request
from app.checks.eligibility import check_eligibility
from app.checks.reason import check_reason, extract_cr_id
from app.models import (
    AIReview,
    AccessRequest,
    CheckResult,
    Decision,
    ITSupportEvidence,
    Outcome,
    ReasonKnowledge,
    RetrievalState,
    ReviewEvidence,
)
from app.ports import ChangeRequestPort


LOGGER = logging.getLogger(__name__)


class Evaluator:
    def __init__(
        self,
        itsupport: ChangeRequestPort,
        now: Callable[[], datetime],
        max_duration_minutes: int,
        excluded_safes: frozenset[str],
        approved_cr_statuses: frozenset[str],
        ai_reviewer: AIReviewer | None = None,
        reason_knowledge: Callable[[], list[ReasonKnowledge]] | None = None,
    ):
        self._itsupport = itsupport
        self._now = now
        self._max_duration = max_duration_minutes
        self._excluded_safes = excluded_safes
        self._approved_cr = approved_cr_statuses
        self._ai_reviewer = ai_reviewer or DisabledAIReviewer()
        self._reason_knowledge = reason_knowledge or (lambda: [])

    def evaluate(self, req: AccessRequest) -> Decision:
        checks: list[CheckResult] = []
        cr_id = extract_cr_id(req.reason)
        cr_evidence = ITSupportEvidence(
            reference_id=cr_id,
            retrieval=RetrievalState.NOT_APPLICABLE if not cr_id else RetrievalState.UNAVAILABLE,
        )
        try:
            checks.append(
                check_eligibility(req, self._now(), self._max_duration, self._excluded_safes)
            )
            checks.append(check_reason(req.reason))
            if cr_id:
                try:
                    cr = self._itsupport.get(cr_id)
                    if cr is None:
                        cr_evidence = ITSupportEvidence(cr_id, RetrievalState.NOT_FOUND)
                    else:
                        cr_evidence = ITSupportEvidence(cr_id, RetrievalState.FOUND, cr)
                    checks.append(check_change_request(req, cr_id, cr, self._approved_cr))
                except Exception as exc:
                    LOGGER.exception("ITSupport change request failed request_id=%s cr_id=%s", req.id, cr_id)
                    cr_evidence = ITSupportEvidence(
                        cr_id, RetrievalState.UNAVAILABLE, error_code=type(exc).__name__
                    )
                    checks.append(
                        CheckResult(
                            "change_request", False,
                            "không thể lấy dữ liệu CR từ ITSupport; không tự duyệt",
                            source="itsupport", code="CR_UNAVAILABLE",
                        )
                    )
        except Exception as exc:  # lỗi dịch vụ ngoài => không tự duyệt
            LOGGER.exception("Policy evaluation failed request_id=%s", req.id)
            checks.append(
                CheckResult(
                    "system", False, f"lỗi khi đánh giá: {type(exc).__name__}",
                    source="system", code="EVALUATION_ERROR",
                )
            )
        try:
            evaluated_at = self._now()
            fingerprint_payload = {
                "request": {
                    "id": req.id, "requester": req.requester, "safe": req.safe,
                    "account": req.account, "reason": req.reason,
                    "start": req.start.isoformat(), "end": req.end.isoformat(),
                    "status": req.status, "target_address": req.target_address,
                    "operation": req.operation, "access_type": req.access_type,
                    "platform": req.platform, "policy_id": req.policy_id,
                },
                "itsupport": asdict(cr_evidence),
            }
            fingerprint = hashlib.sha256(
                json.dumps(fingerprint_payload, ensure_ascii=False, sort_keys=True, default=str).encode()
            ).hexdigest()
            evidence = ReviewEvidence(req, cr_evidence, evaluated_at, fingerprint)
        except Exception as exc:
            LOGGER.exception("Review evidence creation failed request_id=%s", req.id)
            checks.append(CheckResult(
                "system", False, "không tạo được bằng chứng đánh giá; không tự duyệt",
                source="system", code=f"EVIDENCE_{type(exc).__name__}",
            ))
            evaluated_at = datetime.now().astimezone()
            evidence = ReviewEvidence(req, cr_evidence, evaluated_at, "unavailable")

        # Outcome is computed only after every deterministic step, including
        # evidence creation. An evidence failure must fail closed.
        outcome = Outcome.APPROVE if all(c.passed for c in checks) else Outcome.ESCALATE
        try:
            knowledge = (
                self._reason_knowledge()
                if not isinstance(self._ai_reviewer, DisabledAIReviewer)
                else []
            )
            ai_review = self._ai_reviewer.review(
                req, checks, cr_evidence.change_request, knowledge
            )
        except Exception as exc:
            LOGGER.exception("AI reviewer raised unexpectedly request_id=%s", req.id)
            ai_review = AIReview(
                status="unavailable",
                verdict="uncertain",
                summary="Không lấy được đánh giá AI",
                recommendation="Dựa trên policy checks và xử lý theo quyền người duyệt.",
                model=None,
                error_code=type(exc).__name__,
            )
        # AI is advisory only. Its availability or output must never change the
        # deterministic policy outcome or create an approval side effect.
        return Decision(req.id, outcome, checks, evidence=evidence, ai_review=ai_review)
