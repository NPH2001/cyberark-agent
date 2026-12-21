from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class Outcome(str, Enum):
    APPROVE = "APPROVE"
    ESCALATE = "ESCALATE"  # chuyển người có thẩm quyền


class HumanAction(str, Enum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"


@dataclass(frozen=True)
class ReasonKnowledge:
    id: str
    reason_text: str
    category: str
    guidance: str = ""
    enabled: bool = True
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "reason_text": self.reason_text,
            "category": self.category,
            "guidance": self.guidance,
            "enabled": self.enabled,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


@dataclass(frozen=True)
class AccessRequest:
    id: str
    requester: str
    safe: str
    account: str
    reason: str
    start: datetime  # aware
    end: datetime  # aware
    status: str
    # Optional PVWA details.  Keeping these at the end preserves the existing
    # constructor/API while allowing the real IncomingRequests payload to be
    # shown to an operator.
    requester_full_name: str = ""
    operation: str = ""
    access_type: str = ""
    status_title: str = ""
    target_address: str = ""
    platform: str = ""
    policy_id: str = ""
    confirmation_count: int | None = None


@dataclass(frozen=True)
class ChangeRequest:
    id: str
    status: str
    start: datetime  # aware
    end: datetime  # aware
    # Optional, allowlisted ITSupport fields. Never store the raw upstream payload.
    title: str = ""
    description: str = ""
    requester: str = ""
    owner: str = ""
    implementer: str = ""
    service: str = ""
    system: str = ""
    environment: str = ""
    priority: str = ""
    risk: str = ""
    stakeholders: tuple[str, ...] = ()
    approvals: tuple[dict[str, str], ...] = ()


class RetrievalState(str, Enum):
    NOT_APPLICABLE = "not_applicable"
    FOUND = "found"
    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class ITSupportEvidence:
    reference_id: str | None
    retrieval: RetrievalState
    change_request: ChangeRequest | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class ReviewEvidence:
    request: AccessRequest
    itsupport: ITSupportEvidence
    evaluated_at: datetime
    snapshot_fingerprint: str


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str
    source: str = "policy"
    code: str | None = None
    evidence: dict[str, Any] | None = None


@dataclass(frozen=True)
class AIReviewItem:
    check_name: str
    assessment: str
    explanation: str


@dataclass(frozen=True)
class ReasonClassification:
    status: str
    category: str | None = None
    matched_knowledge_id: str | None = None
    confidence: str = "uncertain"
    explanation: str = ""
    model: str | None = None
    error_code: str | None = None
    # Advisory AI assessment; it never determines the approval outcome.
    fit_assessment: str = "uncertain"
    policy_passed: bool | None = None
    policy_code: str | None = None


@dataclass(frozen=True)
class AIReview:
    status: str
    verdict: str
    summary: str
    recommendation: str
    items: list[AIReviewItem] = field(default_factory=list)
    reason_classification: ReasonClassification | None = None
    model: str | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class ReasonFeedback:
    id: str
    reason_id: str | None
    request_id: str | None
    reason_text: str
    predicted_category: str | None
    actual_category: str | None
    feedback: str
    comment: str | None
    actor: str
    created_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "reason_id": self.reason_id,
            "request_id": self.request_id,
            "reason_text": self.reason_text,
            "predicted_category": self.predicted_category,
            "actual_category": self.actual_category,
            "feedback": self.feedback,
            "comment": self.comment,
            "actor": self.actor,
            "created_at": self.created_at.isoformat(),
        }


@dataclass
class Decision:
    request_id: str
    outcome: Outcome
    checks: list[CheckResult] = field(default_factory=list)
    status: str = "EVALUATED"
    evidence: ReviewEvidence | None = None
    ai_review: AIReview | None = None
    action: HumanAction | None = None
    reviewer_reason: str | None = None

    @property
    def reasons(self) -> list[str]:
        return [f"{c.name}: {c.detail}" for c in self.checks if not c.passed]
