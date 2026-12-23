import os
from dataclasses import dataclass
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

_SIMULATION_HOSTS = frozenset({"fake-cyberark", "fake-itsupport", "localhost", "127.0.0.1", "::1"})
_PLACEHOLDER_API_KEYS = frozenset({"", "change-me", "changeme", "simulation-api-key"})


def _bool_env(name: str, default: bool = False) -> bool:
    value = os.getenv(name, "true" if default else "false").strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


def _csv(name: str, default: str) -> frozenset[str]:
    return frozenset(x.strip().lower() for x in os.getenv(name, default).split(",") if x.strip())


def _validate_upstream_url(name: str, value: str, environment: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"{name} must be an absolute HTTP(S) URL")
    if environment != "simulation" and parsed.scheme != "https":
        raise ValueError(f"{name} must use HTTPS outside simulation")
    if environment == "simulation" and parsed.hostname.lower() not in _SIMULATION_HOSTS:
        raise ValueError(f"{name} simulation host is not allowlisted")


@dataclass(frozen=True)
class Settings:
    cyberark_base_url: str
    cyberark_username: str
    cyberark_password: str
    itsupport_base_url: str
    itsupport_token: str
    tz: ZoneInfo
    max_duration_minutes: int
    excluded_safes: frozenset[str]
    approved_cr_statuses: frozenset[str]
    audit_log_path: str
    api_key: str
    cyberark_verify_tls: bool = True
    cyberark_host_header: str | None = None
    itsupport_change_path: str = "api/v3/changes/{id}"
    itsupport_auth_header: str = "authtoken"
    itsupport_auth_scheme: str = ""
    # Optional internal LiteLLM gateway used only for explanatory review.
    cyberark_agent_llm_api_key: str = ""
    cyberark_agent_llm_model: str = "gpt-5.6-luna"
    cyberark_agent_llm_api_base: str = ""
    cyberark_agent_llm_timeout: float = 200.0
    ai_review_enabled: bool = False
    ai_review_trusted_hosts: frozenset[str] = frozenset({"litellm.abbank.vn"})
    environment: str = "production"
    reason_knowledge_path: str = "/data/reason_knowledge.db"
    reason_knowledge_audit_path: str = "/data/reason_knowledge.audit.jsonl"
    # Separate credential for reason-knowledge mutations. The regular API key
    # remains sufficient for read/classify operations.
    reason_knowledge_admin_api_key: str = ""
    # A human rejection is sent to CyberArk (IncomingRequests/{id}/Reject) only when on;
    # off keeps it in the local audit log. Turn on after a contract test with the PVWA.
    cyberark_reject_enabled: bool = False
    ai_review_feedback_path: str = "/data/ai_review_feedback.db"
    # Auto review: scan pending requests and evaluate them (dry run + AI Review) right away.
    # It never approves or rejects on CyberArk. The on/off switch is kept in the store;
    # AUTO_REVIEW_DEFAULT_ENABLED applies only until someone flips it.
    auto_review_db_path: str = "/data/auto_review.db"
    auto_review_worker_enabled: bool = True
    auto_review_default_enabled: bool = False
    auto_review_interval_seconds: int = 30
    auto_review_concurrency: int = 2
    auto_review_max_per_cycle: int = 10
    auto_review_max_attempts: int = 3
    auto_review_retry_base_seconds: int = 60
    auto_review_result_ttl_seconds: int = 1800
    auto_review_retention_days: int = 30

    @classmethod
    def from_env(cls) -> "Settings":
        environment = os.getenv("ENVIRONMENT", "production").strip().lower()
        if environment not in {"production", "simulation"}:
            raise ValueError("ENVIRONMENT must be production or simulation")
        api_key = os.environ["API_KEY"].strip()
        if not api_key or api_key.lower() in _PLACEHOLDER_API_KEYS - {"simulation-api-key"}:
            raise ValueError("API_KEY must be a non-placeholder secret")
        if environment == "production" and api_key.lower() == "simulation-api-key":
            raise ValueError("simulation API_KEY is not allowed in production")
        cyberark_base_url = os.environ["CYBERARK_BASE_URL"]
        itsupport_base_url = os.environ["ITSUPPORT_BASE_URL"]
        _validate_upstream_url("CYBERARK_BASE_URL", cyberark_base_url, environment)
        _validate_upstream_url("ITSUPPORT_BASE_URL", itsupport_base_url, environment)
        return cls(
            cyberark_base_url=cyberark_base_url,
            cyberark_username=os.environ["CYBERARK_USERNAME"],
            cyberark_password=os.environ["CYBERARK_PASSWORD"],
            itsupport_base_url=itsupport_base_url,
            itsupport_token=os.environ["ITSUPPORT_TOKEN"],
            tz=ZoneInfo(os.getenv("TIMEZONE", "Asia/Ho_Chi_Minh")),
            max_duration_minutes=int(os.getenv("POLICY_MAX_DURATION_MINUTES", "240")),
            excluded_safes=_csv("EXCLUDED_SAFES", ""),
            approved_cr_statuses=_csv("APPROVED_CR_STATUSES", "approved,implement,scheduled"),
            audit_log_path=os.getenv("AUDIT_LOG_PATH", "/data/audit.jsonl"),
            api_key=api_key,
            cyberark_verify_tls=os.getenv("CYBERARK_VERIFY_TLS", "true").lower() not in {"0", "false", "no"},
            cyberark_host_header=os.getenv("CYBERARK_HOST_HEADER") or None,
            itsupport_change_path=os.getenv("ITSUPPORT_CHANGE_PATH", "api/v3/changes/{id}"),
            itsupport_auth_header=os.getenv("ITSUPPORT_AUTH_HEADER", "authtoken"),
            itsupport_auth_scheme=os.getenv("ITSUPPORT_AUTH_SCHEME", ""),
            cyberark_agent_llm_api_key=os.getenv("CYBERARK_AGENT_LLM_API_KEY", ""),
            cyberark_agent_llm_model=os.getenv("CYBERARK_AGENT_LLM_MODEL", "gpt-5.6-luna"),
            cyberark_agent_llm_api_base=os.getenv("CYBERARK_AGENT_LLM_API_BASE", ""),
            cyberark_agent_llm_timeout=float(os.getenv("CYBERARK_AGENT_LLM_TIMEOUT", "200")),
            ai_review_enabled=os.getenv("AI_REVIEW_ENABLED", "false").lower() not in {"0", "false", "no"},
            ai_review_trusted_hosts=_csv("AI_REVIEW_TRUSTED_HOSTS", "litellm.abbank.vn"),
            environment=environment,
            reason_knowledge_path=os.getenv("REASON_KNOWLEDGE_PATH", "/data/reason_knowledge.db"),
            reason_knowledge_audit_path=os.getenv(
                "REASON_KNOWLEDGE_AUDIT_PATH", "/data/reason_knowledge.audit.jsonl"
            ),
            reason_knowledge_admin_api_key=os.getenv("REASON_KNOWLEDGE_ADMIN_API_KEY", "").strip(),
            cyberark_reject_enabled=_bool_env("CYBERARK_REJECT_ENABLED", False),
            ai_review_feedback_path=os.getenv(
                "AI_REVIEW_FEEDBACK_PATH", "/data/ai_review_feedback.db"
            ),
            auto_review_db_path=os.getenv("AUTO_REVIEW_DB_PATH", "/data/auto_review.db"),
            auto_review_worker_enabled=_bool_env("AUTO_REVIEW_WORKER_ENABLED", True),
            auto_review_default_enabled=_bool_env("AUTO_REVIEW_DEFAULT_ENABLED", False),
            auto_review_interval_seconds=int(os.getenv("AUTO_REVIEW_INTERVAL_SECONDS", "30")),
            auto_review_concurrency=int(os.getenv("AUTO_REVIEW_CONCURRENCY", "2")),
            auto_review_max_per_cycle=int(os.getenv("AUTO_REVIEW_MAX_PER_CYCLE", "10")),
            auto_review_max_attempts=int(os.getenv("AUTO_REVIEW_MAX_ATTEMPTS", "3")),
            auto_review_retry_base_seconds=int(os.getenv("AUTO_REVIEW_RETRY_BASE_SECONDS", "60")),
            auto_review_result_ttl_seconds=int(os.getenv("AUTO_REVIEW_RESULT_TTL_SECONDS", "1800")),
            auto_review_retention_days=int(os.getenv("AUTO_REVIEW_RETENTION_DAYS", "30")),
        )
