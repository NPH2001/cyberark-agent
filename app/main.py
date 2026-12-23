from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, root_validator, validator

from app.adapters.cyberark import CyberArkClient
from app.adapters.itsupport import ITSupportClient
from app.ai_review import AIReviewer, DisabledAIReviewer, LiteLLMAIReviewer, MisconfiguredAIReviewer
from app.ai_review_feedback import AIReviewFeedbackStore, DuplicateFeedback
from app.audit import AuditLog
from app.config import Settings
from app.evaluator import Evaluator
from app.models import (
    AccessRequest,
    Decision,
    HumanAction,
    ITSupportEvidence,
    ReasonClassification,
    ReasonKnowledge,
)
from app.reason_knowledge import ReasonKnowledgeStore
from app.service import ApprovalService

LOGGER = logging.getLogger(__name__)

app = FastAPI(title="CyberArk AI Approver", docs_url=None, redoc_url=None, openapi_url=None)

_ACTOR_STRIP = re.compile(r"[^A-Za-z0-9._@-]")


class CheckOut(BaseModel):
    name: str
    passed: bool
    detail: str
    source: str = "policy"
    code: str | None = None
    evidence: dict | None = None


class RequestEvidenceOut(BaseModel):
    request_id: str
    requester: str
    full_name: str = ""
    safe: str
    account: str
    reason: str
    operation: str = ""
    access_type: str = ""
    target_address: str = ""
    platform: str = ""
    policy: str = ""
    start: str
    end: str
    status: str
    status_title: str = ""
    confirmation_count: int | None = None


class ChangeRequestOut(BaseModel):
    id: str
    status: str
    planned_start: str
    planned_end: str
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
    stakeholders: list[str] = []
    approvals: list[str] = []


class ITSupportEvidenceOut(BaseModel):
    reference_id: str | None
    retrieval: str
    change_request: ChangeRequestOut | None = None
    error_code: str | None = None


class AIReviewItemOut(BaseModel):
    check_name: str
    assessment: str
    explanation: str


class ReasonClassificationOut(BaseModel):
    status: str
    category: str | None = None
    matched_knowledge_id: str | None = None
    confidence: str
    explanation: str
    model: str | None = None
    error_code: str | None = None
    fit_assessment: str = "uncertain"
    policy_passed: bool | None = None
    policy_code: str | None = None


class AIReviewOut(BaseModel):
    status: str
    verdict: str
    summary: str
    recommendation: str
    items: list[AIReviewItemOut] = []
    reason_classification: ReasonClassificationOut | None = None
    model: str | None = None
    error_code: str | None = None


class HumanDecisionIn(BaseModel):
    action: HumanAction
    snapshot_fingerprint: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")
    comment: str = Field(default="", max_length=1000)


class ReasonKnowledgeIn(BaseModel):
    reason_text: str = Field(min_length=10, max_length=2000)
    category: str = Field(min_length=1, max_length=100)
    guidance: str = Field(default="", max_length=2000)


class ReasonKnowledgeUpdateIn(BaseModel):
    reason_text: str | None = Field(default=None, min_length=10, max_length=2000)
    category: str | None = Field(default=None, min_length=1, max_length=100)
    guidance: str | None = Field(default=None, max_length=2000)


class ReasonKnowledgeOut(BaseModel):
    id: str
    reason_text: str
    category: str
    guidance: str
    enabled: bool
    created_at: str
    updated_at: str


class ReasonKnowledgePage(BaseModel):
    total: int
    items: list[ReasonKnowledgeOut]


class ReasonClassificationIn(BaseModel):
    reason_text: str = Field(min_length=1, max_length=2000)


class AIReviewFeedbackIn(BaseModel):
    snapshot_fingerprint: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")
    ai_verdict: str = Field(pattern=r"^(meets_requirements|does_not_meet_requirements|uncertain)$")
    feedback: str = Field(pattern=r"^(correct|incorrect)$")
    comment: str = Field(default="", max_length=1000)


class AIReviewFeedbackOut(BaseModel):
    id: str
    request_id: str
    snapshot_fingerprint: str
    ai_verdict: str
    feedback: str
    comment: str
    actor: str
    created_at: str


class AIReviewFeedbackPage(BaseModel):
    total: int
    items: list[AIReviewFeedbackOut]


class ReasonFeedbackIn(BaseModel):
    reason_text: str = Field(min_length=1, max_length=2000)
    feedback: str = Field(pattern=r"^(correct|incorrect)$")
    reason_id: str | None = Field(default=None, max_length=200)
    request_id: str | None = Field(default=None, max_length=200)
    predicted_category: str | None = Field(default=None, max_length=100)
    actual_category: str | None = Field(default=None, max_length=100)
    comment: str | None = Field(default=None, max_length=2000)

    @validator("reason_id", "request_id", "predicted_category", "actual_category", "comment", pre=True)
    def blank_strings_to_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @root_validator(skip_on_failure=True)
    def validate_incorrect_feedback(cls, values):
        if values.get("feedback") == "incorrect" and not (
            (values.get("actual_category") and values["actual_category"].strip())
            or (values.get("comment") and values["comment"].strip())
        ):
            raise ValueError("incorrect feedback requires actual_category or comment")
        return values


class ReasonFeedbackOut(BaseModel):
    id: str
    reason_id: str | None = None
    request_id: str | None = None
    reason_text: str
    predicted_category: str | None = None
    actual_category: str | None = None
    feedback: str
    comment: str | None = None
    actor: str
    created_at: str


class ReasonFeedbackPage(BaseModel):
    total: int
    items: list[ReasonFeedbackOut]


class DecisionOut(BaseModel):
    request_id: str
    outcome: str
    applied: bool
    status: str
    reasons: list[str]
    checks: list[CheckOut]
    action: str | None = None
    reviewer_reason: str | None = None
    ai_review: AIReviewOut | None = None
    request: RequestEvidenceOut | None = None
    itsupport: ITSupportEvidenceOut | None = None
    evaluated_at: str | None = None
    snapshot_fingerprint: str | None = None


class PendingOut(BaseModel):
    request_id: str
    requester: str
    full_name: str = ""
    safe: str
    account: str
    reason: str
    operation: str = ""
    access_type: str = ""
    target_address: str = ""
    platform: str = ""
    policy: str = ""
    start: str
    end: str
    status: str
    status_title: str = ""
    confirmation_count: int | None = None


class DecisionsPage(BaseModel):
    total: int
    items: list[dict]


def get_settings() -> Settings:
    if not hasattr(app.state, "settings"):
        app.state.settings = Settings.from_env()
    return app.state.settings


def require_key(x_api_key: str = Header(default=""), s: Settings = Depends(get_settings)) -> None:
    """Mọi route trừ /health cần đúng khoá; so sánh hằng thời gian."""
    if (
        not s.api_key
        or s.api_key.lower() in {"change-me", "changeme"}
        or (getattr(s, "environment", "production") != "simulation" and s.api_key.lower() == "simulation-api-key")
    ):
        raise HTTPException(503, "API key is not safely configured")
    if not secrets.compare_digest(x_api_key.encode(), s.api_key.encode()):
        raise HTTPException(401, "thiếu hoặc sai API key")


def actor_of(x_actor: str = Header(default="")) -> str:
    """Return an explicitly unverified display label; identity comes from auth."""
    cleaned = _ACTOR_STRIP.sub("", x_actor)[:64]
    return f"unverified:{cleaned}" if cleaned else "unverified:unknown"


def _reason_admin_check(s: Settings, supplied: str) -> int | None:
    """None when ``supplied`` may change reason knowledge, else the HTTP status refusing it."""
    configured = s.reason_knowledge_admin_api_key.strip()
    # A separate key is opt-in for backwards compatibility with the existing
    # trusted service-to-service API key. Production deployments should set it.
    if not configured or (
        getattr(s, "environment", "production") != "simulation"
        and configured.lower() in {"change-me", "changeme", "simulation-api-key"}
    ):
        return None if getattr(s, "environment", "production") == "simulation" else 503
    if not secrets.compare_digest(supplied.encode(), configured.encode()):
        return 403
    return None


def require_reason_admin(
    x_reason_admin_key: str = Header(default=""),
    s: Settings = Depends(get_settings),
) -> None:
    """Protect reason-knowledge mutations with a separate admin credential."""
    refused = _reason_admin_check(s, x_reason_admin_key)
    if refused == 503:
        raise HTTPException(503, "reason knowledge admin key is not safely configured")
    if refused == 403:
        raise HTTPException(403, "không có quyền quản trị dữ liệu lý do")


def _build_ai_reviewer(s: Settings):
    if not s.ai_review_enabled:
        return None
    if not s.cyberark_agent_llm_api_key or not s.cyberark_agent_llm_model or not s.cyberark_agent_llm_api_base:
        return MisconfiguredAIReviewer("AI_REVIEW_CONFIG_MISSING")
    try:
        return LiteLLMAIReviewer(
            s.cyberark_agent_llm_api_key,
            s.cyberark_agent_llm_model,
            s.cyberark_agent_llm_api_base,
            s.cyberark_agent_llm_timeout,
            s.ai_review_trusted_hosts,
        )
    except (TypeError, ValueError):
        LOGGER.exception("AI review configuration is invalid")
        return MisconfiguredAIReviewer("AI_REVIEW_CONFIG_INVALID")


def get_ai_review_feedback_store(s: Settings = Depends(get_settings)) -> AIReviewFeedbackStore:
    if not hasattr(app.state, "ai_review_feedback_store"):
        app.state.ai_review_feedback_store = AIReviewFeedbackStore(s.ai_review_feedback_path)
    return app.state.ai_review_feedback_store


def get_reason_knowledge_store(s: Settings = Depends(get_settings)) -> ReasonKnowledgeStore:
    if not hasattr(app.state, "reason_knowledge_store"):
        app.state.reason_knowledge_store = ReasonKnowledgeStore(
            s.reason_knowledge_path, s.reason_knowledge_audit_path
        )
    return app.state.reason_knowledge_store


def _reason_classification_out(value: ReasonClassification | None) -> ReasonClassificationOut | None:
    if value is None:
        return None
    return ReasonClassificationOut(
        status=value.status,
        category=value.category,
        matched_knowledge_id=value.matched_knowledge_id,
        confidence=value.confidence,
        explanation=value.explanation,
        model=value.model,
        error_code=value.error_code,
        fit_assessment=value.fit_assessment,
        policy_passed=value.policy_passed,
        policy_code=value.policy_code,
    )


def _reason_knowledge_out(record: ReasonKnowledge) -> ReasonKnowledgeOut:
    return ReasonKnowledgeOut(
        id=record.id,
        reason_text=record.reason_text,
        category=record.category,
        guidance=record.guidance,
        enabled=record.enabled,
        created_at=record.created_at.isoformat(),
        updated_at=record.updated_at.isoformat(),
    )


def get_service(s: Settings = Depends(get_settings)) -> ApprovalService:
    if not hasattr(app.state, "service"):
        evaluator = Evaluator(
            ITSupportClient(
                s.itsupport_base_url,
                s.itsupport_token,
                s.tz,
                change_path=s.itsupport_change_path,
                auth_header=s.itsupport_auth_header,
                auth_scheme=s.itsupport_auth_scheme,
            ),
            lambda: datetime.now(s.tz),
            s.max_duration_minutes,
            s.excluded_safes,
            s.approved_cr_statuses,
            ai_reviewer=_build_ai_reviewer(s),
            reason_knowledge=lambda: ReasonKnowledgeStore(
                s.reason_knowledge_path, s.reason_knowledge_audit_path
            ).list_active(),
        )
        cyberark = CyberArkClient(
            s.cyberark_base_url,
            s.cyberark_username,
            s.cyberark_password,
            verify_tls=s.cyberark_verify_tls,
            host_header=s.cyberark_host_header,
        )
        app.state.service = ApprovalService(
            cyberark, evaluator, AuditLog(s.audit_log_path),
            reject_on_cyberark=s.cyberark_reject_enabled,
        )
    return app.state.service


def _approval_labels(approvals: tuple[dict[str, str], ...]) -> list[str]:
    labels: list[str] = []
    for approval in approvals:
        values = [approval.get(key, "").strip() for key in ("role", "name", "status")]
        label = " — ".join(value for value in values if value)
        if label:
            labels.append(label)
    return labels


def _request_evidence(r: AccessRequest) -> RequestEvidenceOut:
    return RequestEvidenceOut(
        request_id=r.id,
        requester=r.requester,
        full_name=r.requester_full_name,
        safe=r.safe,
        account=r.account,
        reason=r.reason,
        operation=r.operation,
        access_type=r.access_type,
        target_address=r.target_address,
        platform=r.platform,
        policy=r.policy_id,
        start=r.start.isoformat(),
        end=r.end.isoformat(),
        status=r.status,
        status_title=r.status_title,
        confirmation_count=r.confirmation_count,
    )


def _itsupport_evidence(e: ITSupportEvidence) -> ITSupportEvidenceOut:
    cr = e.change_request
    change = None
    if cr is not None:
        change = ChangeRequestOut(
            id=cr.id,
            status=cr.status,
            planned_start=cr.start.isoformat(),
            planned_end=cr.end.isoformat(),
            title=cr.title,
            description=cr.description,
            requester=cr.requester,
            owner=cr.owner,
            implementer=cr.implementer,
            service=cr.service,
            system=cr.system,
            environment=cr.environment,
            priority=cr.priority,
            risk=cr.risk,
            stakeholders=list(cr.stakeholders),
            approvals=_approval_labels(cr.approvals),
        )
    return ITSupportEvidenceOut(
        reference_id=e.reference_id,
        retrieval=e.retrieval.value,
        change_request=change,
        error_code=e.error_code,
    )


def _out(d: Decision, applied: bool) -> DecisionOut:
    evidence = d.evidence
    return DecisionOut(
        request_id=d.request_id,
        outcome=d.outcome.value,
        applied=applied,
        status=d.status,
        reasons=d.reasons,
        checks=[CheckOut(**c.__dict__) for c in d.checks],
        action=d.action.value if d.action else None,
        reviewer_reason=d.reviewer_reason,
        ai_review=(AIReviewOut(
            status=d.ai_review.status,
            verdict=d.ai_review.verdict,
            summary=d.ai_review.summary,
            recommendation=d.ai_review.recommendation,
            items=[AIReviewItemOut(**item.__dict__) for item in d.ai_review.items],
            reason_classification=_reason_classification_out(d.ai_review.reason_classification),
            model=d.ai_review.model,
            error_code=d.ai_review.error_code,
        ) if d.ai_review else None),
        request=_request_evidence(evidence.request) if evidence else None,
        itsupport=_itsupport_evidence(evidence.itsupport) if evidence else None,
        evaluated_at=evidence.evaluated_at.isoformat() if evidence else None,
        snapshot_fingerprint=evidence.snapshot_fingerprint if evidence else None,
    )


def _pending_out(r: AccessRequest) -> PendingOut:
    return PendingOut(
        request_id=r.id,
        requester=r.requester,
        full_name=r.requester_full_name,
        safe=r.safe,
        account=r.account,
        reason=r.reason,
        operation=r.operation,
        access_type=r.access_type,
        target_address=r.target_address,
        platform=r.platform,
        policy=r.policy_id,
        start=r.start.isoformat(),
        end=r.end.isoformat(),
        status=r.status,
        status_title=r.status_title,
        confirmation_count=r.confirmation_count,
    )


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/capabilities", dependencies=[Depends(require_key)])
def capabilities(
    s: Settings = Depends(get_settings),
    feedback_store: AIReviewFeedbackStore = Depends(get_ai_review_feedback_store),
    x_reason_admin_key: str = Header(default="", alias="X-Reason-Admin-Key"),
) -> dict[str, bool]:
    """What the caller's server-side credentials can use now; changes nothing."""
    return {
        # Batch apply is removed; still sent as false for BFFs that require the field.
        "batch_apply_enabled": False,
        # Reading needs only the API key, but the tab is offered when its admin
        # mutations would also be accepted for the credential the BFF holds.
        "reason_knowledge_enabled": _reason_admin_check(s, x_reason_admin_key) is None,
        "reject_enabled": s.cyberark_reject_enabled,
        "ai_review_feedback_enabled": feedback_store.available,
    }


@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc: Exception):
    LOGGER.exception("Unhandled API exception method=%s path=%s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "internal server error"})


@app.get("/reason-knowledge", response_model=ReasonKnowledgePage, dependencies=[Depends(require_key)])
@app.get("/api/security/reason-knowledge", response_model=ReasonKnowledgePage, dependencies=[Depends(require_key)])
def list_reason_knowledge(
    include_disabled: bool = False,
    search: str = Query(default="", max_length=200),
    category: str | None = Query(default=None, max_length=100),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    store: ReasonKnowledgeStore = Depends(get_reason_knowledge_store),
):
    """List operator examples for the reason-data tab; active records by default."""
    try:
        items, total = store.page(include_disabled, search, category, limit, offset)
        return ReasonKnowledgePage(total=total, items=[_reason_knowledge_out(item) for item in items])
    except RuntimeError as exc:
        raise HTTPException(503, "reason knowledge store unavailable") from exc


@app.post(
    "/reason-knowledge",
    response_model=ReasonKnowledgeOut,
    status_code=201,
    dependencies=[Depends(require_key), Depends(require_reason_admin)],
)
@app.post(
    "/api/security/reason-knowledge",
    response_model=ReasonKnowledgeOut,
    status_code=201,
    dependencies=[Depends(require_key), Depends(require_reason_admin)],
)
def create_reason_knowledge(
    body: ReasonKnowledgeIn,
    actor: str = Depends(actor_of),
    store: ReasonKnowledgeStore = Depends(get_reason_knowledge_store),
):
    try:
        return _reason_knowledge_out(
            store.create(body.reason_text.strip(), body.category.strip(), body.guidance.strip(), actor)
        )
    except ValueError as exc:
        status = 409 if "duplicate" in str(exc) else 422
        raise HTTPException(status, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, "reason knowledge store unavailable") from exc


def get_reason_classifier(s: Settings = Depends(get_settings)) -> AIReviewer:
    return _build_ai_reviewer(s) or DisabledAIReviewer()


@app.post("/reason-knowledge/classify", response_model=ReasonClassificationOut, dependencies=[Depends(require_key)])
@app.post("/api/security/reason-knowledge/classify", response_model=ReasonClassificationOut, dependencies=[Depends(require_key)])
def classify_reason(
    body: ReasonClassificationIn,
    store: ReasonKnowledgeStore = Depends(get_reason_knowledge_store),
    classifier: AIReviewer = Depends(get_reason_classifier),
):
    """Classify a reason for operator feedback; never affects approval policy."""
    try:
        return _reason_classification_out(classifier.classify_reason(body.reason_text.strip(), store.list_active()))
    except RuntimeError as exc:
        raise HTTPException(503, "reason knowledge store unavailable") from exc


@app.post(
    "/reason-knowledge/feedback",
    response_model=ReasonFeedbackOut,
    status_code=201,
    dependencies=[Depends(require_key)],
)
@app.post(
    "/api/security/reason-knowledge/feedback",
    response_model=ReasonFeedbackOut,
    status_code=201,
    dependencies=[Depends(require_key)],
)
def add_reason_feedback(
    body: ReasonFeedbackIn,
    actor: str = Depends(actor_of),
    store: ReasonKnowledgeStore = Depends(get_reason_knowledge_store),
):
    try:
        item = store.add_feedback(
            reason_text=body.reason_text,
            feedback=body.feedback,
            actor=actor,
            reason_id=body.reason_id,
            request_id=body.request_id,
            predicted_category=body.predicted_category,
            actual_category=body.actual_category,
            comment=body.comment,
        )
        return item.to_dict()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, "reason knowledge store unavailable") from exc


@app.get("/reason-knowledge/feedback", response_model=ReasonFeedbackPage, dependencies=[Depends(require_key)])
@app.get("/api/security/reason-knowledge/feedback", response_model=ReasonFeedbackPage, dependencies=[Depends(require_key)])
def list_reason_feedback(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    store: ReasonKnowledgeStore = Depends(get_reason_knowledge_store),
):
    try:
        items, total = store.list_feedback(limit, offset)
        return ReasonFeedbackPage(
            total=total,
            items=[
                ReasonFeedbackOut(
                    id=item["id"],
                    reason_id=item.get("reason_id"),
                    request_id=item.get("request_id"),
                    reason_text=item["reason_text"],
                    predicted_category=item.get("predicted_category"),
                    actual_category=item.get("actual_category"),
                    feedback=item["feedback"],
                    comment=item.get("comment"),
                    actor=item["actor"],
                    created_at=item["created_at"],
                )
                for item in items
            ],
        )
    except RuntimeError as exc:
        raise HTTPException(503, "reason feedback store unavailable") from exc


@app.patch(
    "/reason-knowledge/{record_id}",
    response_model=ReasonKnowledgeOut,
    dependencies=[Depends(require_key), Depends(require_reason_admin)],
)
@app.patch(
    "/api/security/reason-knowledge/{record_id}",
    response_model=ReasonKnowledgeOut,
    dependencies=[Depends(require_key), Depends(require_reason_admin)],
)
def update_reason_knowledge(
    body: ReasonKnowledgeUpdateIn,
    record_id: str = Path(pattern=r"^rk-[A-Za-z0-9_-]{8,64}$"),
    actor: str = Depends(actor_of),
    store: ReasonKnowledgeStore = Depends(get_reason_knowledge_store),
):
    try:
        return _reason_knowledge_out(
            store.update(
                record_id,
                reason_text=body.reason_text.strip() if body.reason_text is not None else None,
                category=body.category.strip() if body.category is not None else None,
                guidance=body.guidance.strip() if body.guidance is not None else None,
                actor=actor,
            )
        )
    except KeyError as exc:
        raise HTTPException(404, "reason knowledge record not found") from exc
    except ValueError as exc:
        status = 409 if "duplicate" in str(exc) else 422
        raise HTTPException(status, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, "reason knowledge store unavailable") from exc


@app.delete(
    "/reason-knowledge/{record_id}",
    response_model=ReasonKnowledgeOut,
    dependencies=[Depends(require_key), Depends(require_reason_admin)],
)
@app.delete(
    "/api/security/reason-knowledge/{record_id}",
    response_model=ReasonKnowledgeOut,
    dependencies=[Depends(require_key), Depends(require_reason_admin)],
)
def disable_reason_knowledge(
    record_id: str = Path(pattern=r"^rk-[A-Za-z0-9_-]{8,64}$"),
    actor: str = Depends(actor_of),
    store: ReasonKnowledgeStore = Depends(get_reason_knowledge_store),
):
    try:
        return _reason_knowledge_out(store.disable(record_id, actor))
    except KeyError as exc:
        raise HTTPException(404, "reason knowledge record not found") from exc
    except RuntimeError as exc:
        raise HTTPException(503, "reason knowledge store unavailable") from exc


@app.get("/requests/pending", response_model=list[PendingOut], dependencies=[Depends(require_key)])
def list_pending(svc: ApprovalService = Depends(get_service)):
    """Yêu cầu đang chờ trên CyberArk: chỉ liệt kê, không đánh giá, không ghi audit."""
    try:
        return [_pending_out(r) for r in svc.list_pending()]
    except Exception as exc:
        LOGGER.exception("Pending request listing failed")
        raise HTTPException(502, f"không lấy được danh sách pending: {type(exc).__name__}") from exc


@app.get("/decisions", response_model=DecisionsPage, dependencies=[Depends(require_key)])
def decisions(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    s: Settings = Depends(get_settings),
):
    """Nhật ký quyết định (data/audit.jsonl), mới nhất trước."""
    try:
        items, total = AuditLog(s.audit_log_path).read(limit, offset)
    except RuntimeError as exc:
        raise HTTPException(503, "audit log unavailable") from exc
    return DecisionsPage(total=total, items=items)


@app.post(
    "/requests/process-pending",
    response_model=list[DecisionOut],
    dependencies=[Depends(require_key)],
)
def process_pending(
    dry_run: bool = True,
    actor: str = Depends(actor_of),
    svc: ApprovalService = Depends(get_service),
):
    """Đánh giá thử mọi request pending, không bao giờ gọi Confirm trên CyberArk.

    Duyệt hàng loạt (``dry_run=false``) đã gỡ: trả 410. Duyệt thật từng request qua
    ``POST /requests/{request_id}/human-decision`` kèm ``snapshot_fingerprint``.
    """
    if not dry_run:
        raise HTTPException(
            410,
            "dry_run=false đã gỡ: duyệt từng request qua POST /requests/{request_id}/human-decision"
            " kèm snapshot_fingerprint",
        )
    try:
        return [_out(d, False) for d in svc.evaluate_all_pending(actor=actor)]
    except Exception as exc:
        LOGGER.exception("Pending request processing failed")
        raise HTTPException(502, f"không xử lý được danh sách pending: {type(exc).__name__}") from exc


@app.get(
    "/requests/{request_id}/review",
    response_model=DecisionOut,
    dependencies=[Depends(require_key)],
)
def review(
    request_id: str,
    svc: ApprovalService = Depends(get_service),
):
    """Read-only review snapshot; unlike evaluate, this does not write audit."""
    try:
        return _out(svc.review(request_id), False)
    except Exception as exc:
        LOGGER.exception("Request review failed request_id=%s", request_id)
        raise HTTPException(502, f"không lấy được review request: {type(exc).__name__}") from exc


@app.post(
    "/requests/{request_id}/reconcile",
    response_model=DecisionOut,
    dependencies=[Depends(require_key)],
)
def reconcile(
    request_id: str,
    actor: str = Depends(actor_of),
    svc: ApprovalService = Depends(get_service),
):
    try:
        decision, applied = svc.reconcile(request_id, actor)
    except Exception as exc:
        LOGGER.exception("Request reconciliation failed request_id=%s", request_id)
        raise HTTPException(502, f"không đối soát được request: {type(exc).__name__}") from exc
    return _out(decision, applied)


@app.post(
    "/requests/{request_id}/human-decision",
    response_model=DecisionOut,
    dependencies=[Depends(require_key)],
)
def human_decision(
    request_id: str,
    body: HumanDecisionIn,
    actor: str = Depends(actor_of),
    svc: ApprovalService = Depends(get_service),
):
    """Submit an explicit reviewer decision after a server-side review."""
    if body.action is HumanAction.REJECT and not body.comment.strip():
        raise HTTPException(422, "comment is required for rejection")
    try:
        decision, applied = svc.submit_human_decision(
            request_id,
            body.action,
            body.snapshot_fingerprint,
            body.comment,
            actor,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        LOGGER.exception("Human decision failed request_id=%s", request_id)
        raise HTTPException(502, f"không xử lý được quyết định người duyệt: {type(exc).__name__}") from exc
    return _out(decision, applied)


@app.post(
    "/requests/{request_id}/ai-review-feedback",
    response_model=AIReviewFeedbackOut,
    status_code=201,
    dependencies=[Depends(require_key)],
)
def add_ai_review_feedback(
    body: AIReviewFeedbackIn,
    request_id: str = Path(min_length=1, max_length=200),
    actor: str = Depends(actor_of),
    store: AIReviewFeedbackStore = Depends(get_ai_review_feedback_store),
):
    """Record whether the AI Review was right; advisory data, never read by policy."""
    try:
        return store.add(
            request_id=request_id,
            snapshot_fingerprint=body.snapshot_fingerprint,
            ai_verdict=body.ai_verdict,
            feedback=body.feedback,
            comment=body.comment,
            actor=actor,
        )
    except DuplicateFeedback as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, "AI review feedback store unavailable") from exc


@app.get("/ai-review-feedback", response_model=AIReviewFeedbackPage, dependencies=[Depends(require_key)])
def list_ai_review_feedback(
    request_id: str | None = Query(None, min_length=1, max_length=200),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    store: AIReviewFeedbackStore = Depends(get_ai_review_feedback_store),
):
    try:
        items, total = store.list(limit, offset, request_id)
    except RuntimeError as exc:
        raise HTTPException(503, "AI review feedback store unavailable") from exc
    return AIReviewFeedbackPage(total=total, items=items)


@app.post(
    "/requests/{request_id}/evaluate",
    response_model=DecisionOut,
    dependencies=[Depends(require_key)],
)
def evaluate(
    request_id: str,
    dry_run: bool = True,
    actor: str = Depends(actor_of),
    svc: ApprovalService = Depends(get_service),
):
    """Chỉ đánh giá, không bao giờ gọi Confirm trên CyberArk.

    ``dry_run=false`` (duyệt không kèm snapshot) đã gỡ: trả 410 và không ghi gì. Duyệt thật một
    request đi qua ``/human-decision`` với ``snapshot_fingerprint`` mà người duyệt đã xem.
    """
    if not dry_run:
        raise HTTPException(
            410, "dry_run=false đã gỡ: dùng POST /requests/{request_id}/human-decision kèm snapshot_fingerprint"
        )
    try:
        d = svc.evaluate(request_id, actor=actor)
    except Exception as exc:
        LOGGER.exception("Request evaluation failed request_id=%s", request_id)
        raise HTTPException(502, f"không xử lý được request: {type(exc).__name__}") from exc
    return _out(d, False)
