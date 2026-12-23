"""Reviewer feedback on AI Review results.

Advisory data only: nothing here is read by the policy engine or the approval
flow. One feedback per (request, reviewed snapshot, actor); the UNIQUE
constraint makes concurrent duplicates fail without a separate lock.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

AI_VERDICTS = frozenset({"meets_requirements", "does_not_meet_requirements", "uncertain"})
FEEDBACK_VALUES = frozenset({"correct", "incorrect"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_review_feedback (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    snapshot_fingerprint TEXT NOT NULL,
    ai_verdict TEXT NOT NULL,
    feedback TEXT NOT NULL CHECK (feedback IN ('correct', 'incorrect')),
    comment TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (request_id, snapshot_fingerprint, actor)
);
CREATE INDEX IF NOT EXISTS ix_ai_review_feedback_created
    ON ai_review_feedback (created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_ai_review_feedback_request
    ON ai_review_feedback (request_id, created_at DESC);
"""
_COLUMNS = "id, request_id, snapshot_fingerprint, ai_verdict, feedback, comment, actor, created_at"


class DuplicateFeedback(ValueError):
    """The same actor already gave feedback on this reviewed snapshot."""


class AIReviewFeedbackStore:
    def __init__(self, path: str):
        self._path = Path(path)
        self._init_error: RuntimeError | None = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(self._connect()) as db:
                db.executescript(_SCHEMA)
        except (OSError, sqlite3.DatabaseError) as exc:
            self._init_error = RuntimeError("AI review feedback store is unavailable")
            self._init_error.__cause__ = exc

    @property
    def available(self) -> bool:
        return self._init_error is None

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 10000")
        return db

    def _db(self) -> sqlite3.Connection:
        if self._init_error is not None:
            raise self._init_error
        try:
            return self._connect()
        except sqlite3.DatabaseError as exc:
            raise RuntimeError("AI review feedback store is unavailable") from exc

    def add(
        self,
        *,
        request_id: str,
        snapshot_fingerprint: str,
        ai_verdict: str,
        feedback: str,
        comment: str,
        actor: str,
    ) -> dict:
        comment = comment.strip()
        if ai_verdict not in AI_VERDICTS:
            raise ValueError("unknown ai_verdict")
        if feedback not in FEEDBACK_VALUES:
            raise ValueError("unknown feedback")
        if feedback == "incorrect" and not comment:
            raise ValueError("comment is required when the AI review is incorrect")
        row = {
            "id": f"arf-{uuid4().hex}",
            "request_id": request_id,
            "snapshot_fingerprint": snapshot_fingerprint.lower(),
            "ai_verdict": ai_verdict,
            "feedback": feedback,
            "comment": comment,
            "actor": actor,
            "created_at": datetime.now(UTC).isoformat(),
        }
        try:
            with closing(self._db()) as db:
                db.execute(
                    f"INSERT INTO ai_review_feedback ({_COLUMNS}) VALUES "
                    "(:id, :request_id, :snapshot_fingerprint, :ai_verdict, :feedback, :comment, :actor, :created_at)",
                    row,
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateFeedback("feedback already recorded for this review") from exc
        except sqlite3.DatabaseError as exc:
            raise RuntimeError("AI review feedback store is unavailable") from exc
        return row

    def list(self, limit: int, offset: int, request_id: str | None = None) -> tuple[list[dict], int]:
        where, args = ("WHERE request_id = ?", [request_id]) if request_id else ("", [])
        try:
            with closing(self._db()) as db:
                total = db.execute(f"SELECT COUNT(*) FROM ai_review_feedback {where}", args).fetchone()[0]
                rows = db.execute(
                    f"SELECT {_COLUMNS} FROM ai_review_feedback {where} "
                    "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                    [*args, limit, offset],
                ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise RuntimeError("AI review feedback store is unavailable") from exc
        return [dict(row) for row in rows], total
