"""Tự động quét request pending trên CyberArk và đánh giá thử ngay (policy + AI Review).

Mỗi lượt (``interval_seconds`` một lần, hoặc ngay khi bấm "Chạy ngay"; khoá trong process và
lease trong store nên không bao giờ chạy chồng, kể cả khi nhiều replica/worker uvicorn):

1. *quét*: ``list_pending`` một lần; request mới vào hàng đợi ``queued``; request có dữ liệu
   duyệt thay đổi (``APPROVAL_FIELDS``) hoặc kết quả cũ hơn ``result_ttl_seconds`` vào lại
   hàng đợi; request không còn pending thành ``closed``;
2. *phân bổ*: lấy tối đa ``max_per_cycle`` request ``queued`` đã tới lượt, ưu tiên giờ bắt
   đầu truy cập sớm nhất, rồi đánh giá song song tối đa ``concurrency`` request (giới hạn tải
   lên ITSupport và LLM);
3. *đánh giá*: ``evaluate`` = đọc lại chi tiết request trên CyberArk, đánh giá thử + ghi audit
   như nút "Đánh giá thử" (cùng dữ liệu và fingerprint với đường duyệt). Lỗi được thử
   lại với backoff tăng dần, quá ``max_attempts`` lần thì ``failed`` chờ người bấm đánh giá lại.

Luồng này **không bao giờ** gọi Confirm/Reject trên CyberArk: duyệt thật vẫn chỉ qua
``POST /requests/{id}/human-decision`` gắn với snapshot người duyệt đã xem. Kết quả trong hàng
đợi và ý kiến bổ sung chỉ để người duyệt tham khảo; policy không đọc chúng.

Công tắc bật/tắt lưu bền qua khởi động lại, mỗi lần đổi đều ghi lại người đổi và thời điểm.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.models import AccessRequest, Decision, RetrievalState
from app.service import APPROVAL_FIELDS

LOGGER = logging.getLogger(__name__)

#: Người thực hiện ghi vào audit cho các lượt đánh giá tự động.
AUTO_ACTOR = "auto-review"
STATES = ("queued", "running", "evaluated", "failed", "closed")
OPEN_STATES = ("queued", "running", "evaluated", "failed")
#: Backoff không vượt quá mức này dù đã thử nhiều lần.
MAX_RETRY_SECONDS = 3600
#: Lease để chỉ một worker (replica/worker uvicorn) chạy lượt tại một thời điểm. Worker giữ
#: lease gia hạn mỗi LEASE_SECONDS/4 trong suốt lượt; worker treo/chết quá LEASE_SECONDS thì
#: worker khác tiếp quản (và đưa request nó bỏ dở về queued).
LEASE_KEY = "worker_lease"
LEASE_SECONDS = 120
#: Giới hạn ý kiến bổ sung cho một request (chống làm phình DB).
MAX_COMMENTS_PER_REQUEST = 50


class CommentLimitReached(Exception):
    """Request đã có ``MAX_COMMENTS_PER_REQUEST`` ý kiến."""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_queue (
    request_id TEXT PRIMARY KEY,
    request_key TEXT NOT NULL,
    requester TEXT NOT NULL DEFAULT '',
    full_name TEXT NOT NULL DEFAULT '',
    safe TEXT NOT NULL DEFAULT '',
    account TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    evaluated_at TEXT,
    outcome TEXT,
    status TEXT,
    snapshot_fingerprint TEXT,
    reasons TEXT NOT NULL DEFAULT '[]',
    ai_status TEXT,
    ai_verdict TEXT,
    ai_summary TEXT,
    ai_recommendation TEXT,
    error_code TEXT
);
CREATE INDEX IF NOT EXISTS ix_review_queue_due ON review_queue (state, next_attempt_at, start_at);
CREATE TABLE IF NOT EXISTS control (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    actor TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS control_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_comments (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    snapshot_fingerprint TEXT,
    comment TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_review_comments_request
    ON review_comments (request_id, created_at DESC);
"""
_ITEM_COLUMNS = (
    "request_id, requester, full_name, safe, account, reason, start_at, end_at, state, attempts, "
    "next_attempt_at, first_seen_at, updated_at, evaluated_at, outcome, status, "
    "snapshot_fingerprint, reasons, ai_status, ai_verdict, ai_summary, ai_recommendation, error_code"
)
_COMMENT_COLUMNS = "id, request_id, snapshot_fingerprint, comment, actor, created_at"
_UNAVAILABLE = "auto review store is unavailable"


def request_key(req: AccessRequest) -> str:
    """Khoá của dữ liệu duyệt: đổi khi một trường trong ``APPROVAL_FIELDS`` đổi."""
    payload = {name: str(getattr(req, name)) for name in APPROVAL_FIELDS}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def transient_error(decision: Decision) -> str | None:
    """Mã lỗi tạm khi đánh giá thiếu dữ liệu vì dịch vụ ngoài lỗi (đáng thử lại), else None.

    Evaluator bắt lỗi ITSupport/AI và vẫn trả ``Decision``; kết quả đó không phải kết luận
    cuối. AI ``disabled``/``misconfigured`` là cấu hình, thử lại không đổi gì nên không tính.
    """
    evidence = decision.evidence
    if evidence is not None and evidence.itsupport.retrieval is RetrievalState.UNAVAILABLE:
        return "CR_UNAVAILABLE"
    if any(check.code == "EVALUATION_ERROR" for check in decision.checks):
        return "EVALUATION_ERROR"
    if decision.ai_review is not None and decision.ai_review.status == "unavailable":
        return "AI_UNAVAILABLE"
    return None


def _result_values(decision: Decision, now: datetime) -> dict:
    """Cột kết quả của một lần đánh giá (cả khi lỗi tạm, để người duyệt vẫn thấy)."""
    ai = decision.ai_review
    evidence = decision.evidence
    return {
        "evaluated_at": _iso(evidence.evaluated_at) if evidence else _iso(now),
        "outcome": decision.outcome.value, "status": decision.status,
        "fingerprint": evidence.snapshot_fingerprint if evidence else None,
        "reasons": json.dumps(decision.reasons, ensure_ascii=False),
        "ai_status": ai.status if ai else None, "ai_verdict": ai.verdict if ai else None,
        "ai_summary": ai.summary if ai else None,
        "ai_recommendation": ai.recommendation if ai else None,
    }


_RESULT_SET = (
    "evaluated_at = :evaluated_at, outcome = :outcome, status = :status, "
    "snapshot_fingerprint = :fingerprint, reasons = :reasons, ai_status = :ai_status, "
    "ai_verdict = :ai_verdict, ai_summary = :ai_summary, ai_recommendation = :ai_recommendation"
)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


@dataclass(frozen=True)
class AutoReviewConfig:
    interval_seconds: int = 30
    concurrency: int = 2
    max_per_cycle: int = 10
    max_attempts: int = 3
    retry_base_seconds: int = 60
    #: Kết quả evaluated cũ hơn mức này được đánh giá lại: kết quả còn phụ thuộc thời điểm
    #: đánh giá, trạng thái CR, reason knowledge và AI, không chỉ dữ liệu CyberArk.
    result_ttl_seconds: int = 1800
    #: Request closed quá số ngày này bị xoá khỏi hàng đợi cùng ý kiến của nó.
    retention_days: int = 30

    def __post_init__(self) -> None:
        bounds = {
            "interval_seconds": (10, 3600),
            "concurrency": (1, 8),
            "max_per_cycle": (1, 100),
            "max_attempts": (1, 10),
            "retry_base_seconds": (5, MAX_RETRY_SECONDS),
            "result_ttl_seconds": (60, 86400),
            "retention_days": (1, 3650),
        }
        for name, (low, high) in bounds.items():
            value = getattr(self, name)
            if not low <= value <= high:
                raise ValueError(f"auto review {name} must be between {low} and {high}")

    def retry_delay(self, attempts: int) -> int:
        """Giây chờ trước lần thử thứ ``attempts + 1``: gấp đôi sau mỗi lần lỗi."""
        return min(self.retry_base_seconds * 2 ** max(attempts - 1, 0), MAX_RETRY_SECONDS)


@dataclass
class CycleStats:
    started_at: str
    trigger: str
    pending: int = 0
    queued_new: int = 0
    requeued: int = 0
    refreshed: int = 0
    closed: int = 0
    purged: int = 0
    evaluated: int = 0
    failed: int = 0
    #: Đã đánh giá nhưng không lưu: request đổi hoặc bị worker khác tiếp quản trong lúc đó.
    discarded: int = 0
    duration_seconds: float = 0.0
    error: str | None = None
    #: True: worker khác đang giữ lease, lượt này không làm gì (không ghi last_cycle).
    skipped: bool = False
    request_ids: list[str] = field(default_factory=list)


class AutoReviewStore:
    """Hàng đợi, công tắc và ý kiến bổ sung trong một file SQLite; mỗi thao tác một kết nối."""

    def __init__(self, path: str):
        self._path = Path(path)
        self._init_error: RuntimeError | None = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(self._connect()) as db:
                db.executescript(_SCHEMA)
        except (OSError, sqlite3.DatabaseError) as exc:
            self._init_error = RuntimeError(_UNAVAILABLE)
            self._init_error.__cause__ = exc

    @property
    def available(self) -> bool:
        return self._init_error is None

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 10000")
        return db

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """Một giao dịch ghi; lỗi SQLite thành ``RuntimeError`` (API trả 503)."""
        if self._init_error is not None:
            raise self._init_error
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    yield db
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
                db.execute("COMMIT")
        except sqlite3.DatabaseError as exc:
            raise RuntimeError(_UNAVAILABLE) from exc

    # -- hàng đợi ------------------------------------------------------------------------

    def sync_pending(self, requests: list[AccessRequest], now: datetime) -> tuple[int, int, int]:
        """Đưa danh sách pending vừa quét vào hàng đợi; trả (mới, vào lại, đã đóng)."""
        stamp = _iso(now)
        new = requeued = 0
        with self._tx() as db:
            known = {
                row["request_id"]: (row["request_key"], row["state"])
                for row in db.execute("SELECT request_id, request_key, state FROM review_queue")
            }
            for req in requests:
                key = request_key(req)
                fields = {
                    "request_id": req.id, "request_key": key, "requester": req.requester,
                    "full_name": req.requester_full_name, "safe": req.safe,
                    "account": req.account, "reason": req.reason,
                    "start_at": _iso(req.start), "end_at": _iso(req.end), "now": stamp,
                }
                previous = known.get(req.id)
                if previous is None:
                    db.execute(
                        "INSERT INTO review_queue (request_id, request_key, requester, full_name, "
                        "safe, account, reason, start_at, end_at, state, next_attempt_at, "
                        "first_seen_at, updated_at) VALUES (:request_id, :request_key, :requester, "
                        ":full_name, :safe, :account, :reason, :start_at, :end_at, 'queued', :now, "
                        ":now, :now)",
                        fields,
                    )
                    new += 1
                elif previous[0] != key or previous[1] == "closed":
                    db.execute(
                        "UPDATE review_queue SET request_key = :request_key, requester = :requester, "
                        "full_name = :full_name, safe = :safe, account = :account, reason = :reason, "
                        "start_at = :start_at, end_at = :end_at, state = 'queued', attempts = 0, "
                        "next_attempt_at = :now, updated_at = :now, error_code = NULL "
                        "WHERE request_id = :request_id",
                        fields,
                    )
                    requeued += 1
            seen = {req.id for req in requests}
            gone = [
                rid for rid, (_, state) in known.items() if state in OPEN_STATES and rid not in seen
            ]
            for rid in gone:
                db.execute(
                    "UPDATE review_queue SET state = 'closed', updated_at = ? WHERE request_id = ?",
                    (stamp, rid),
                )
        return new, requeued, len(gone)

    def expire_results(self, evaluated_before: datetime, now: datetime) -> int:
        """Đưa kết quả ``evaluated`` lưu trước ``evaluated_before`` vào lại hàng đợi."""
        stamp = _iso(now)
        with self._tx() as db:
            return db.execute(
                "UPDATE review_queue SET state = 'queued', attempts = 0, next_attempt_at = ?, "
                "updated_at = ? WHERE state = 'evaluated' AND updated_at <= ?",
                (stamp, stamp, _iso(evaluated_before)),
            ).rowcount

    def purge(self, before: datetime) -> int:
        """Xoá request closed (lần đổi cuối) trước ``before`` và ý kiến cũ hơn ``before`` của
        request không còn mở; trả số request đã xoá. Audit JSONL không bị ảnh hưởng."""
        cutoff = _iso(before)
        open_states = ", ".join(f"'{state}'" for state in OPEN_STATES)
        with self._tx() as db:
            purged = db.execute(
                "DELETE FROM review_queue WHERE state = 'closed' AND updated_at <= ?", (cutoff,)
            ).rowcount
            db.execute(
                "DELETE FROM review_comments WHERE created_at <= ? AND request_id NOT IN "
                f"(SELECT request_id FROM review_queue WHERE state IN ({open_states}))",
                (cutoff,),
            )
        return purged

    def claim_due(self, limit: int, now: datetime) -> list[str]:
        """Đánh dấu ``running`` tối đa ``limit`` request tới lượt, giờ bắt đầu sớm nhất trước."""
        stamp = _iso(now)
        with self._tx() as db:
            ids = [
                row["request_id"]
                for row in db.execute(
                    "SELECT request_id FROM review_queue WHERE state = 'queued' "
                    "AND next_attempt_at <= ? ORDER BY start_at ASC, first_seen_at ASC LIMIT ?",
                    (stamp, limit),
                )
            ]
            db.executemany(
                "UPDATE review_queue SET state = 'running', updated_at = ? WHERE request_id = ?",
                [(stamp, rid) for rid in ids],
            )
        return ids

    def release_running(self, now: datetime) -> int:
        """Lượt trước bị ngắt (khởi động lại): đưa ``running`` về ``queued``."""
        with self._tx() as db:
            return db.execute(
                "UPDATE review_queue SET state = 'queued', updated_at = ? WHERE state = 'running'",
                (_iso(now),),
            ).rowcount

    def save_result(self, req: AccessRequest, decision: Decision, now: datetime) -> bool:
        """Lưu kết quả; False (không lưu) khi request đã đổi hoặc đóng trong lúc đánh giá."""
        values = {
            "request_id": req.id, "request_key": request_key(req), "now": _iso(now),
            **_result_values(decision, now),
        }
        with self._tx() as db:
            return db.execute(
                f"UPDATE review_queue SET state = 'evaluated', updated_at = :now, {_RESULT_SET}, "
                "error_code = NULL WHERE request_id = :request_id AND request_key = :request_key "
                "AND state = 'running'",
                values,
            ).rowcount == 1

    def save_failure(
        self, req: AccessRequest, error_code: str, now: datetime, config: AutoReviewConfig,
        decision: Decision | None = None,
    ) -> str:
        """Ghi một lần lỗi; trả trạng thái mới (``queued`` chờ thử lại hoặc ``failed``).

        ``decision``: kết quả thiếu dữ liệu của lần lỗi tạm, lưu lại để người duyệt vẫn thấy.
        """
        with self._tx() as db:
            row = db.execute(
                "SELECT attempts FROM review_queue WHERE request_id = ? AND request_key = ? "
                "AND state = 'running'",
                (req.id, request_key(req)),
            ).fetchone()
            if row is None:
                return "changed"
            attempts = row["attempts"] + 1
            state = "failed" if attempts >= config.max_attempts else "queued"
            retry_at = now + timedelta(seconds=config.retry_delay(attempts))
            values = {
                "request_id": req.id, "state": state, "attempts": attempts,
                "retry_at": _iso(retry_at), "now": _iso(now), "error_code": error_code[:100],
            }
            result_set = ""
            if decision is not None:
                values.update(_result_values(decision, now))
                result_set = f", {_RESULT_SET}"
            db.execute(
                "UPDATE review_queue SET state = :state, attempts = :attempts, "
                "next_attempt_at = :retry_at, updated_at = :now, error_code = :error_code"
                f"{result_set} WHERE request_id = :request_id",
                values,
            )
        return state

    def requeue(self, request_id: str, now: datetime) -> dict:
        """Người duyệt yêu cầu đánh giá lại ở lượt tới.

        Raises:
            KeyError: không có trong hàng đợi.
            ValueError: request đã đóng hoặc đang được đánh giá.
        """
        stamp = _iso(now)
        with self._tx() as db:
            row = db.execute(
                "SELECT state FROM review_queue WHERE request_id = ?", (request_id,)
            ).fetchone()
            if row is None:
                raise KeyError(request_id)
            if row["state"] in {"closed", "running"}:
                raise ValueError(f"request is {row['state']}")
            db.execute(
                "UPDATE review_queue SET state = 'queued', attempts = 0, next_attempt_at = ?, "
                "updated_at = ?, error_code = NULL WHERE request_id = ?",
                (stamp, stamp, request_id),
            )
        return self.get(request_id)

    def has_request(self, request_id: str) -> bool:
        with self._tx() as db:
            return db.execute(
                "SELECT 1 FROM review_queue WHERE request_id = ?", (request_id,)
            ).fetchone() is not None

    def get(self, request_id: str) -> dict:
        items, _ = self._select("WHERE q.request_id = ?", [request_id], 1, 0)
        if not items:
            raise KeyError(request_id)
        return items[0]

    def list(self, state: str | None, limit: int, offset: int) -> tuple[list[dict], int]:
        """Các request trong hàng đợi; request đang mở trước, giờ bắt đầu sớm nhất trước."""
        where, args = ("WHERE q.state = ?", [state]) if state else ("", [])
        return self._select(where, args, limit, offset)

    def _select(self, where: str, args: list, limit: int, offset: int) -> tuple[list[dict], int]:
        with self._tx() as db:
            total = db.execute(f"SELECT COUNT(*) FROM review_queue q {where}", args).fetchone()[0]
            rows = db.execute(
                f"SELECT {', '.join('q.' + c.strip() for c in _ITEM_COLUMNS.split(','))}, "
                "(SELECT COUNT(*) FROM review_comments c WHERE c.request_id = q.request_id) "
                f"AS comment_count FROM review_queue q {where} "
                "ORDER BY q.state = 'closed', q.start_at ASC, q.request_id LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["reasons"] = json.loads(item["reasons"] or "[]")
            items.append(item)
        return items, total

    def counts(self) -> dict[str, int]:
        with self._tx() as db:
            found = dict(
                db.execute("SELECT state, COUNT(*) FROM review_queue GROUP BY state").fetchall()
            )
        return {state: found.get(state, 0) for state in STATES}

    # -- công tắc ------------------------------------------------------------------------

    def control(self, key: str) -> dict | None:
        with self._tx() as db:
            row = db.execute(
                "SELECT value, actor, updated_at FROM control WHERE key = ?", (key,)
            ).fetchone()
        return dict(row) if row else None

    def set_control(self, key: str, value: str, actor: str, now: datetime, event: bool) -> None:
        """Lưu một giá trị điều khiển; ``event`` ghi thêm lịch sử (người đổi, thời điểm)."""
        stamp = _iso(now)
        with self._tx() as db:
            db.execute(
                "INSERT INTO control (key, value, actor, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value, actor = excluded.actor, "
                "updated_at = excluded.updated_at",
                (key, value, actor, stamp),
            )
            if event:
                db.execute(
                    "INSERT INTO control_events (key, value, actor, created_at) VALUES (?, ?, ?, ?)",
                    (key, value, actor, stamp),
                )

    def control_events(self, key: str, limit: int) -> list[dict]:
        with self._tx() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT value, actor, created_at FROM control_events WHERE key = ? "
                    "ORDER BY id DESC LIMIT ?",
                    (key, limit),
                )
            ]

    # -- lease giữa các worker -----------------------------------------------------------

    @staticmethod
    def _lease(db: sqlite3.Connection) -> dict | None:
        row = db.execute("SELECT value FROM control WHERE key = ?", (LEASE_KEY,)).fetchone()
        return json.loads(row["value"]) if row else None

    @staticmethod
    def _write_lease(db: sqlite3.Connection, owner: str, now: datetime, ttl: int) -> None:
        value = json.dumps({"owner": owner, "expires_at": _iso(now + timedelta(seconds=ttl))})
        db.execute(
            "INSERT INTO control (key, value, actor, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, actor = excluded.actor, "
            "updated_at = excluded.updated_at",
            (LEASE_KEY, value, owner, _iso(now)),
        )

    def acquire_lease(self, owner: str, now: datetime, ttl: int) -> bool:
        """Nhận lease nếu chưa ai giữ, mình đang giữ, hoặc lease cũ đã hết hạn."""
        with self._tx() as db:
            lease = self._lease(db)
            if lease and lease["owner"] != owner and lease["expires_at"] > _iso(now):
                return False
            self._write_lease(db, owner, now, ttl)
        return True

    def renew_lease(self, owner: str, now: datetime, ttl: int) -> bool:
        """Gia hạn; False khi lease đã thuộc worker khác (mình bị coi là treo)."""
        with self._tx() as db:
            lease = self._lease(db)
            if not lease or lease["owner"] != owner:
                return False
            self._write_lease(db, owner, now, ttl)
        return True

    def release_lease(self, owner: str, now: datetime) -> int:
        """Trả lease; nếu còn là chủ thì đưa ``running`` bỏ dở về ``queued`` (trả số đó)."""
        with self._tx() as db:
            lease = self._lease(db)
            if not lease or lease["owner"] != owner:
                return 0
            db.execute("DELETE FROM control WHERE key = ?", (LEASE_KEY,))
            return db.execute(
                "UPDATE review_queue SET state = 'queued', updated_at = ? WHERE state = 'running'",
                (_iso(now),),
            ).rowcount

    # -- ý kiến bổ sung ------------------------------------------------------------------

    def add_comment(
        self, request_id: str, comment: str, actor: str, now: datetime,
        snapshot_fingerprint: str | None = None,
    ) -> dict:
        comment = comment.strip()
        if not comment:
            raise ValueError("comment must not be blank")
        row = {
            "id": f"rc-{uuid4().hex}",
            "request_id": request_id,
            "snapshot_fingerprint": snapshot_fingerprint.lower() if snapshot_fingerprint else None,
            "comment": comment[:1000],
            "actor": actor,
            "created_at": _iso(now),
        }
        with self._tx() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM review_comments WHERE request_id = ?", (request_id,)
            ).fetchone()[0]
            if count >= MAX_COMMENTS_PER_REQUEST:
                raise CommentLimitReached(request_id)
            db.execute(
                f"INSERT INTO review_comments ({_COMMENT_COLUMNS}) VALUES (:id, :request_id, "
                ":snapshot_fingerprint, :comment, :actor, :created_at)",
                row,
            )
        return row

    def comments(self, request_id: str, limit: int, offset: int) -> tuple[list[dict], int]:
        with self._tx() as db:
            total = db.execute(
                "SELECT COUNT(*) FROM review_comments WHERE request_id = ?", (request_id,)
            ).fetchone()[0]
            rows = db.execute(
                f"SELECT {_COMMENT_COLUMNS} FROM review_comments WHERE request_id = ? "
                "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (request_id, limit, offset),
            ).fetchall()
        return [dict(row) for row in rows], total


ENABLED_KEY = "enabled"
LAST_CYCLE_KEY = "last_cycle"


class AutoReviewer:
    """Worker nền: quét -> phân bổ -> đánh giá, theo công tắc bật/tắt lưu trong store."""

    def __init__(
        self,
        list_pending: Callable[[], list[AccessRequest]],
        evaluate: Callable[[AccessRequest], Decision],
        store: AutoReviewStore,
        config: AutoReviewConfig,
        *,
        default_enabled: bool = False,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._list_pending = list_pending
        self._evaluate = evaluate
        self._store = store
        self.config = config
        self._default_enabled = default_enabled
        self._clock = clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._manual = False
        self._thread: threading.Thread | None = None
        self._owner = f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"

    # -- điều khiển ----------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        saved = self._store.control(ENABLED_KEY)
        return self._default_enabled if saved is None else saved["value"] == "1"

    @property
    def running(self) -> bool:
        return self._lock.locked()

    @property
    def worker_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def set_enabled(self, enabled: bool, actor: str) -> None:
        """Bật/tắt chạy tự động ngay và nhớ qua khởi động lại; lượt đang chạy vẫn chạy hết."""
        self._store.set_control(ENABLED_KEY, "1" if enabled else "0", actor, self._clock(), True)
        LOGGER.info("Auto review %s by %s", "enabled" if enabled else "disabled", actor)
        if enabled:
            self._wake.set()  # quét ngay, không chờ hết chu kỳ

    def trigger(self) -> bool:
        """Chạy một lượt ngay (kể cả khi đang tắt); False khi đang có lượt chạy (lượt tới vẫn
        chạy ngay sau đó)."""
        busy = self.running
        self._manual = True
        self._wake.set()
        return not busy

    def start(self) -> None:
        # Không đụng tới request running ở đây: có thể worker khác đang đánh giá chúng. Lượt
        # đầu tiên nhận được lease sẽ đưa request bỏ dở về queued.
        if self.worker_alive:
            return
        self._warn_if_default_is_overridden()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="auto-review", daemon=True)
        self._thread.start()

    def _warn_if_default_is_overridden(self) -> None:
        """AUTO_REVIEW_DEFAULT_ENABLED chỉ dùng tới lần bật/tắt đầu: nói rõ khi nó bị lấn."""
        try:
            saved = self._store.control(ENABLED_KEY)
        except RuntimeError:
            return  # status/endpoint sẽ báo store không dùng được
        if saved is not None and (saved["value"] == "1") != self._default_enabled:
            LOGGER.warning(
                "Auto review is %s by the saved switch (%s at %s); AUTO_REVIEW_DEFAULT_ENABLED=%s "
                "is ignored once someone has flipped the switch",
                "on" if saved["value"] == "1" else "off", saved["actor"], saved["updated_at"],
                str(self._default_enabled).lower(),
            )

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def status(self) -> dict:
        saved = self._store.control(ENABLED_KEY)
        last = self._store.control(LAST_CYCLE_KEY)
        return {
            "enabled": self.enabled,
            # "default": AUTO_REVIEW_DEFAULT_ENABLED; "switch": ai đó đã bật/tắt (lưu bền).
            "enabled_source": "default" if saved is None else "switch",
            "changed_by": saved["actor"] if saved else None,
            "changed_at": saved["updated_at"] if saved else None,
            "running": self.running,
            "worker_alive": self.worker_alive,
            "config": asdict(self.config),
            "counts": self._store.counts(),
            "last_cycle": json.loads(last["value"]) if last else None,
            "history": self._store.control_events(ENABLED_KEY, 10),
        }

    # -- một lượt ------------------------------------------------------------------------

    def run_cycle(self, trigger: str = "schedule") -> CycleStats:
        """Một lượt quét + đánh giá; lỗi quét được ghi vào ``last_cycle`` và không làm chết
        worker. Không bao giờ duyệt/từ chối trên CyberArk.

        Chỉ worker giữ lease mới chạy lượt (worker khác: ``skipped``). Vì chỉ chủ lease được
        claim, mọi ``running`` lúc bắt đầu/kết thúc lượt đều bỏ dở (worker trước chết/treo, lỗi
        store khi lưu kết quả): đưa về ``queued`` để không kẹt tới lần khởi động lại sau."""
        with self._lock:
            stats = CycleStats(_iso(self._clock()), trigger)
            try:
                leader = self._store.acquire_lease(self._owner, self._clock(), LEASE_SECONDS)
            except RuntimeError as exc:
                LOGGER.exception("Auto review could not take the worker lease")
                stats.error = type(exc).__name__
                return stats
            if not leader:
                stats.skipped = True
                LOGGER.info("Auto review cycle (%s) skipped: another worker holds the lease", trigger)
                return stats
            heartbeat = self._start_heartbeat()
            try:
                return self._run_leased_cycle(stats)
            finally:
                heartbeat.set()
                self._release_lease()

    def _run_leased_cycle(self, stats: CycleStats) -> CycleStats:
        started = time.monotonic()
        trigger = stats.trigger
        self._release_orphans()
        try:
            pending = {req.id: req for req in self._list_pending()}
            stats.pending = len(pending)
            stats.queued_new, stats.requeued, stats.closed = self._store.sync_pending(
                list(pending.values()), self._clock()
            )
            now = self._clock()
            stats.refreshed = self._store.expire_results(
                now - timedelta(seconds=self.config.result_ttl_seconds), now
            )
            stats.purged = self._store.purge(now - timedelta(days=self.config.retention_days))
            due = [
                pending[rid]
                for rid in self._store.claim_due(self.config.max_per_cycle, self._clock())
                if rid in pending
            ]
            stats.request_ids = [req.id for req in due]
            with ThreadPoolExecutor(
                max_workers=self.config.concurrency, thread_name_prefix="auto-review-eval"
            ) as pool:
                for result in pool.map(self._evaluate_one, due):
                    setattr(stats, result, getattr(stats, result) + 1)
        except Exception as exc:  # CyberArk/store lỗi: ghi lại, lượt sau thử tiếp
            LOGGER.exception("Auto review cycle failed")
            stats.error = type(exc).__name__
        stats.duration_seconds = round(time.monotonic() - started, 3)
        try:
            self._store.set_control(
                LAST_CYCLE_KEY, json.dumps(asdict(stats)), AUTO_ACTOR, self._clock(), False
            )
        except RuntimeError:
            LOGGER.exception("Auto review could not record its last cycle")
        LOGGER.info(
            "Auto review cycle (%s): pending=%d new=%d requeued=%d refreshed=%d closed=%d "
            "purged=%d evaluated=%d failed=%d discarded=%d error=%s %.1fs",
            trigger, stats.pending, stats.queued_new, stats.requeued, stats.refreshed,
            stats.closed, stats.purged,
            stats.evaluated, stats.failed, stats.discarded, stats.error, stats.duration_seconds,
        )
        return stats

    def _start_heartbeat(self) -> threading.Event:
        """Gia hạn lease trong lúc lượt chạy (một lượt có thể chờ LLM lâu hơn LEASE_SECONDS)."""
        done = threading.Event()

        def beat() -> None:
            while not done.wait(LEASE_SECONDS / 4):
                try:
                    if not self._store.renew_lease(self._owner, self._clock(), LEASE_SECONDS):
                        LOGGER.warning("Auto review lost its worker lease to another worker")
                        return
                except RuntimeError:
                    LOGGER.exception("Auto review could not renew its worker lease")

        threading.Thread(target=beat, name="auto-review-lease", daemon=True).start()
        return done

    def _release_lease(self) -> None:
        try:
            released = self._store.release_lease(self._owner, self._clock())
        except RuntimeError:
            LOGGER.exception("Auto review could not release its worker lease")
            return
        if released:
            LOGGER.warning("Auto review: %d interrupted evaluations queued again", released)

    def _release_orphans(self) -> None:
        try:
            released = self._store.release_running(self._clock())
        except RuntimeError:
            LOGGER.exception("Auto review could not release interrupted evaluations")
            return
        if released:
            LOGGER.warning("Auto review: %d interrupted evaluations queued again", released)

    def _evaluate_one(self, req: AccessRequest) -> str:
        """Đánh giá một request: ``evaluated``, ``failed`` hoặc ``discarded`` (kết quả không
        lưu vì request đã đổi/bị worker khác tiếp quản). Không raise để một request lỗi
        không huỷ cả lượt."""
        try:
            decision = self._evaluate(req)
        except Exception as exc:
            LOGGER.exception("Auto review evaluation failed request_id=%s", req.id)
            self._record_failure(req, type(exc).__name__)
            return "failed"
        error_code = transient_error(decision)
        if error_code is not None:
            LOGGER.warning("Auto review request_id=%s incomplete: %s", req.id, error_code)
            self._record_failure(req, error_code, decision)
            return "failed"
        try:
            saved = self._store.save_result(req, decision, self._clock())
        except RuntimeError:
            LOGGER.exception("Auto review could not save result request_id=%s", req.id)
            self._record_failure(req, "STORE_ERROR")
            return "failed"
        if not saved:
            LOGGER.info("Auto review request_id=%s result discarded: changed meanwhile", req.id)
            return "discarded"
        return "evaluated"

    def _record_failure(
        self, req: AccessRequest, error_code: str, decision: Decision | None = None
    ) -> None:
        try:
            state = self._store.save_failure(
                req, error_code, self._clock(), self.config, decision
            )
        except RuntimeError:
            # Vẫn running: cuối lượt (hoặc đầu lượt sau) đưa về queued.
            LOGGER.exception("Auto review could not record failure request_id=%s", req.id)
            return
        LOGGER.info("Auto review request_id=%s is now %s", req.id, state)

    def _loop(self) -> None:
        while not self._stop.is_set():
            manual, self._manual = self._manual, False
            try:
                if manual or self.enabled:
                    self.run_cycle("manual" if manual else "schedule")
            except Exception:  # store không đọc được công tắc: chờ lượt sau
                LOGGER.exception("Auto review loop error")
            if self._manual:
                continue  # "Chạy ngay" bấm trong lúc lượt vừa rồi đang chạy
            self._wake.wait(self.config.interval_seconds)
            self._wake.clear()
