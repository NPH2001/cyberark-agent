"""SQLite persistence for advisory reason knowledge and classification feedback."""
from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from unicodedata import normalize
from uuid import uuid4

from app.models import ReasonFeedback, ReasonKnowledge

_ACTOR_STRIP = re.compile(r"[^A-Za-z0-9._@:-]")
_SPACE = re.compile(r"\s+")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS security_reason_knowledge (
    id TEXT PRIMARY KEY,
    reason_text TEXT NOT NULL,
    category TEXT NOT NULL,
    guidance TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_security_reason_knowledge_enabled_updated
    ON security_reason_knowledge (enabled, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_security_reason_knowledge_category
    ON security_reason_knowledge (category);
CREATE TABLE IF NOT EXISTS security_reason_feedback (
    id TEXT PRIMARY KEY,
    reason_text TEXT NOT NULL,
    feedback TEXT NOT NULL CHECK (feedback IN ('correct', 'incorrect')),
    reason_id TEXT,
    request_id TEXT,
    predicted_category TEXT,
    actual_category TEXT,
    comment TEXT,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_security_reason_feedback_created
    ON security_reason_feedback (created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_security_reason_feedback_reason
    ON security_reason_feedback (reason_id, created_at DESC);
"""


class ReasonKnowledgeStore:
    """Thread/process-safe SQLite store with a redact-safe JSONL audit sidecar."""

    def __init__(self, path: str, audit_path: str | None = None):
        self._path = Path(path)
        self._lock_path = Path(f"{path}.lock")
        self._audit_path = Path(audit_path) if audit_path else Path(f"{path}.audit.jsonl")
        self._init_error: RuntimeError | None = None
        self._prepare_legacy_file()
        if self._init_error is None:
            try:
                self._initialize()
            except (OSError, sqlite3.DatabaseError) as exc:
                self._init_error = RuntimeError("reason knowledge store is unavailable")
                self._init_error.__cause__ = exc

    def _prepare_legacy_file(self) -> None:
        """Migrate the former JSON list without destroying an unreadable file."""
        if not self._path.exists() or self._path.stat().st_size == 0:
            return
        try:
            with self._path.open("rb") as file:
                header = file.read(16)
            if header == b"SQLite format 3\x00":
                return
            with self._path.open(encoding="utf-8") as file:
                records = json.load(file)
            if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
                raise ValueError("legacy store is corrupted")
            backup = self._path.with_suffix(self._path.suffix + ".legacy.json")
            os.replace(self._path, backup)
            self._legacy_records = records
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self._init_error = RuntimeError("reason knowledge store is unavailable")
            self._init_error.__cause__ = exc

    def _initialize(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(_SCHEMA)
            legacy = getattr(self, "_legacy_records", [])
            if legacy:
                for raw in legacy:
                    item = self._record(raw)
                    db.execute(
                        """INSERT OR IGNORE INTO security_reason_knowledge
                        (id, reason_text, category, guidance, enabled, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (item.id, item.reason_text, item.category, item.guidance,
                         int(item.enabled), item.created_at.isoformat(), item.updated_at.isoformat()),
                    )
                db.commit()
                del self._legacy_records

    def _check(self) -> None:
        if self._init_error is not None:
            raise self._init_error

    def _connect(self) -> sqlite3.Connection:
        self._check()
        db = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.create_function("fold_vi", 1, self._fold)
        db.execute("PRAGMA busy_timeout = 10000")
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._check()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _audit_locked(self, event: str, record_id: str, actor: str, category: str = "",
                      outcome: str = "success") -> None:
        self._audit_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "record_id": record_id,
            "category": category[:100],
            "actor": _ACTOR_STRIP.sub("", actor)[:128] or "unknown",
            "outcome": outcome,
        }
        with self._audit_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
            file.flush()
            os.fsync(file.fileno())

    @staticmethod
    def _fold(value: str) -> str:
        value = _SPACE.sub(" ", value.strip())
        return normalize("NFC", value).casefold()

    @staticmethod
    def _strict_bool(value: object) -> bool:
        if not isinstance(value, bool):
            raise ValueError("enabled must be a boolean")
        return value

    @staticmethod
    def _parse_datetime(value: object) -> datetime:
        parsed = datetime.fromisoformat(str(value))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    @classmethod
    def _record(cls, raw: dict) -> ReasonKnowledge:
        try:
            return ReasonKnowledge(
                id=str(raw["id"]),
                reason_text=str(raw["reason_text"]),
                category=str(raw["category"]),
                guidance=str(raw.get("guidance", "")),
                enabled=cls._strict_bool(raw.get("enabled", True)),
                created_at=cls._parse_datetime(raw["created_at"]),
                updated_at=cls._parse_datetime(raw["updated_at"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("reason knowledge store is corrupted") from exc

    @classmethod
    def _row_record(cls, row: sqlite3.Row) -> ReasonKnowledge:
        return ReasonKnowledge(
            id=row["id"], reason_text=row["reason_text"], category=row["category"],
            guidance=row["guidance"], enabled=bool(row["enabled"]),
            created_at=cls._parse_datetime(row["created_at"]),
            updated_at=cls._parse_datetime(row["updated_at"]),
        )

    @staticmethod
    def _normalize_fields(reason_text: str, category: str, guidance: str) -> tuple[str, str, str]:
        reason_text = _SPACE.sub(" ", reason_text.strip())
        category = _SPACE.sub(" ", category.strip())
        guidance = guidance.strip()
        if not reason_text or not category:
            raise ValueError("reason_text and category are required")
        if len(reason_text) < 10 or len(reason_text) > 2000:
            raise ValueError("reason_text must be between 10 and 2000 characters")
        if len(category) > 100:
            raise ValueError("category must be at most 100 characters")
        if len(guidance) > 2000:
            raise ValueError("guidance must be at most 2000 characters")
        return reason_text, category, guidance

    def _filtered(self, include_disabled: bool, search: str, category: str | None,
                  limit: int | None = None, offset: int = 0) -> tuple[list[ReasonKnowledge], int]:
        self._check()
        clauses: list[str] = []
        params: list[object] = []
        if not include_disabled:
            clauses.append("enabled = 1")
        needle = self._fold(search)
        if needle:
            clauses.append("(fold_vi(reason_text) LIKE ? OR fold_vi(category) LIKE ? OR fold_vi(guidance) LIKE ?)")
            value = f"%{needle}%"
            params.extend([value, value, value])
        category = category.strip() if category else ""
        if category:
            clauses.append("category = ?")
            params.append(category)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as db:
            total = db.execute(f"SELECT COUNT(*) FROM security_reason_knowledge {where}", params).fetchone()[0]
            sql = f"SELECT * FROM security_reason_knowledge {where} ORDER BY updated_at DESC, id DESC"
            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                params.extend([limit, offset])
            rows = db.execute(sql, params).fetchall()
        return [self._row_record(row) for row in rows], int(total)

    def list(self, include_disabled: bool = False, search: str = "",
             category: str | None = None) -> list[ReasonKnowledge]:
        return self._filtered(include_disabled, search, category)[0]

    def page(self, include_disabled: bool = False, search: str = "", category: str | None = None,
             limit: int = 20, offset: int = 0) -> tuple[list[ReasonKnowledge], int]:
        return self._filtered(include_disabled, search, category, limit, offset)

    def list_active(self) -> list[ReasonKnowledge]:
        return self._filtered(False, "", None)[0]

    def create(self, reason_text: str, category: str, guidance: str, actor: str) -> ReasonKnowledge:
        reason_text, category, guidance = self._normalize_fields(reason_text, category, guidance)
        now = datetime.now(timezone.utc)
        record = ReasonKnowledge(f"rk-{uuid4().hex}", reason_text, category, guidance, True, now, now)
        with self._locked(), self._connect() as db:
            duplicate = db.execute(
                """SELECT 1 FROM security_reason_knowledge WHERE enabled = 1
                AND fold_vi(reason_text) = ? AND fold_vi(category) = ? LIMIT 1""",
                (self._fold(reason_text), self._fold(category)),
            ).fetchone()
            if duplicate:
                raise ValueError("duplicate active reason knowledge")
            db.execute(
                """INSERT INTO security_reason_knowledge
                (id, reason_text, category, guidance, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, 1, ?, ?)""",
                (record.id, record.reason_text, record.category, record.guidance,
                 record.created_at.isoformat(), record.updated_at.isoformat()),
            )
            db.commit()
            self._audit_locked("reason_knowledge.create", record.id, actor, record.category)
        return record

    def update(self, record_id: str, *, reason_text: str | None = None,
               category: str | None = None, guidance: str | None = None,
               enabled: bool | None = None, actor: str) -> ReasonKnowledge:
        with self._locked(), self._connect() as db:
            row = db.execute("SELECT * FROM security_reason_knowledge WHERE id = ?", (record_id,)).fetchone()
            if row is None:
                raise KeyError(record_id)
            current = self._row_record(row)
            text, cat, guide = self._normalize_fields(
                reason_text if reason_text is not None else current.reason_text,
                category if category is not None else current.category,
                guidance if guidance is not None else current.guidance,
            )
            next_enabled = current.enabled if enabled is None else self._strict_bool(enabled)
            duplicate = db.execute(
                """SELECT 1 FROM security_reason_knowledge WHERE id != ? AND enabled = 1
                AND fold_vi(reason_text) = ? AND fold_vi(category) = ? LIMIT 1""",
                (record_id, self._fold(text), self._fold(cat)),
            ).fetchone() if next_enabled else None
            if duplicate:
                raise ValueError("duplicate active reason knowledge")
            updated = ReasonKnowledge(current.id, text, cat, guide, next_enabled,
                                     current.created_at, datetime.now(timezone.utc))
            db.execute(
                """UPDATE security_reason_knowledge SET reason_text=?, category=?, guidance=?,
                enabled=?, updated_at=? WHERE id=?""",
                (updated.reason_text, updated.category, updated.guidance, int(updated.enabled),
                 updated.updated_at.isoformat(), updated.id),
            )
            db.commit()
            event = "reason_knowledge.disable" if not updated.enabled and current.enabled else "reason_knowledge.update"
            self._audit_locked(event, updated.id, actor, updated.category)
            return updated

    def disable(self, record_id: str, actor: str) -> ReasonKnowledge:
        with self._locked(), self._connect() as db:
            row = db.execute("SELECT * FROM security_reason_knowledge WHERE id = ?", (record_id,)).fetchone()
            if row is None:
                raise KeyError(record_id)
            current = self._row_record(row)
            if current.enabled:
                updated_at = datetime.now(timezone.utc).isoformat()
                db.execute("UPDATE security_reason_knowledge SET enabled=0, updated_at=? WHERE id=?",
                           (updated_at, record_id))
                db.commit()
                self._audit_locked("reason_knowledge.disable", record_id, actor, current.category)
                row = db.execute("SELECT * FROM security_reason_knowledge WHERE id = ?", (record_id,)).fetchone()
            return self._row_record(row)

    def add_feedback(self, *, reason_text: str, feedback: str, actor: str,
                     reason_id: str | None = None, request_id: str | None = None,
                     predicted_category: str | None = None, actual_category: str | None = None,
                     comment: str | None = None) -> ReasonFeedback:
        reason_text = _SPACE.sub(" ", reason_text.strip())
        if not reason_text or len(reason_text) > 2000:
            raise ValueError("reason_text must be between 1 and 2000 characters")
        if feedback not in {"correct", "incorrect"}:
            raise ValueError("feedback must be correct or incorrect")
        normalized: dict[str, str | None] = {}
        for name, value, max_length in (
            ("reason_id", reason_id, 200), ("request_id", request_id, 200),
            ("predicted_category", predicted_category, 100), ("actual_category", actual_category, 100),
            ("comment", comment, 2000),
        ):
            value = value.strip() if isinstance(value, str) else None
            if value == "":
                value = None
            if value is not None and len(value) > max_length:
                raise ValueError(f"{name} must be at most {max_length} characters")
            normalized[name] = value
        if feedback == "incorrect" and not (normalized["actual_category"] or normalized["comment"]):
            raise ValueError("incorrect feedback requires actual_category or comment")
        item = ReasonFeedback(
            id=f"rf-{uuid4().hex}", reason_id=normalized["reason_id"], request_id=normalized["request_id"],
            reason_text=reason_text, predicted_category=normalized["predicted_category"],
            actual_category=normalized["actual_category"], feedback=feedback,
            comment=normalized["comment"], actor=_ACTOR_STRIP.sub("", actor)[:128] or "unknown",
            created_at=datetime.now(timezone.utc),
        )
        with self._locked(), self._connect() as db:
            db.execute(
                """INSERT INTO security_reason_feedback
                (id, reason_text, feedback, reason_id, request_id, predicted_category,
                 actual_category, comment, created_at, actor)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (item.id, item.reason_text, item.feedback, item.reason_id, item.request_id,
                 item.predicted_category, item.actual_category, item.comment,
                 item.created_at.isoformat(), item.actor),
            )
            db.commit()
            self._audit_locked("reason_knowledge.feedback", item.id, item.actor)
        return item

    def _validate_legacy_feedback_audit(self) -> None:
        try:
            with self._audit_path.open(encoding="utf-8") as file:
                for line in file:
                    if not line.strip():
                        continue
                    item = json.loads(line)
                    if isinstance(item, dict) and item.get("event") == "reason_feedback":
                        required = {"id", "reason_text", "feedback", "actor", "created_at"}
                        if not required.issubset(item) or item.get("feedback") not in {"correct", "incorrect"}:
                            raise RuntimeError("reason feedback store is corrupted")
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("reason feedback store is unavailable") from exc

    def list_feedback(self, limit: int = 20, offset: int = 0) -> tuple[list[dict], int]:
        self._validate_legacy_feedback_audit()
        with self._connect() as db:
            total = db.execute("SELECT COUNT(*) FROM security_reason_feedback").fetchone()[0]
            rows = db.execute(
                "SELECT * FROM security_reason_feedback ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [dict(row) for row in rows], int(total)
