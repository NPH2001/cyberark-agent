import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from app.models import Decision

#: Events of a human rejection sent to CyberArk (CYBERARK_REJECT_ENABLED).
#: Thao tác vận hành không gắn với request: có trong file audit nhưng không phải quyết định,
#: nên ``read`` (trang "Lịch sử quyết định") bỏ qua. Client hiện có coi mọi dòng là quyết định.
OPERATIONAL_EVENTS = frozenset({"auto_review_toggle"})

_REJECTION_EVENTS = (
    "human_rejection_started", "human_rejection_uncertain", "human_rejection_applied",
    "human_rejection_reconciled_confirmed", "human_rejection_reconciled_not_applied",
)

class AuditLog:
    """Ghi JSONL bền vững và khóa liên process cho audit/operation state."""

    def __init__(self, path: str):
        self._path = Path(path)
        self._lock_path = Path(f"{path}.lock")

    @contextmanager
    def locked(self) -> Iterator[None]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _write(self, entry: dict) -> None:
        payload = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._path.open("a", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())

    def record_locked(
        self, decision: Decision, actor: str, applied: bool, event: str = "decision"
    ) -> None:
        """Write one event while the caller owns ``locked()``."""
        entry = {
            "ts": datetime.now(UTC).isoformat(),
            "actor": actor,
            "actor_verified": False,
            "request_id": decision.request_id,
            "outcome": decision.outcome.value,
            "status": decision.status,
            "applied": applied,
            "event": event,
            "checks": [asdict(c) for c in decision.checks],
        }
        if decision.action is not None:
            entry["action"] = decision.action.value
        if decision.reviewer_reason:
            entry["reviewer_reason"] = decision.reviewer_reason[:1000]
        if decision.evidence is not None:
            entry["snapshot_fingerprint"] = decision.evidence.snapshot_fingerprint
        self._write(entry)

    def record_event(self, event: str, actor: str, **fields) -> None:
        """Một thao tác vận hành không gắn với request (vd. bật/tắt auto review)."""
        if event not in OPERATIONAL_EVENTS:
            raise ValueError(f"unknown operational event: {event}")
        entry = {
            "ts": datetime.now(UTC).isoformat(),
            "actor": actor,
            "actor_verified": False,
            "event": event,
            **fields,
        }
        with self.locked():
            self._write(entry)

    def record(self, decision: Decision, actor: str, applied: bool, event: str = "decision") -> None:
        with self.locked():
            self.record_locked(decision, actor, applied, event)

    def _operation_state_locked(self, request_id: str) -> str | None:
        """Return the latest durable approval state for a request."""
        try:
            with self._path.open(encoding="utf-8") as f:
                state = None
                for line in f:
                    if not line.strip():
                        continue
                    entry = self._parse_entry(line)
                    if entry.get("request_id") == request_id:
                        event = entry.get("event")
                        if event in {
                            "approval_started", "approval_failed", "approval_uncertain", "approval_applied",
                            "approval_reconciled_confirmed", "approval_reconciled_not_applied",
                            "human_approval_started", "human_approval_applied",
                            "human_approval_uncertain", "human_rejected",
                            "human_approval_reconciled_confirmed", "human_approval_reconciled_not_applied",
                            *_REJECTION_EVENTS,
                        }:
                            state = event
                return state
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, ValueError) as exc:
            raise RuntimeError("audit log is corrupted; refusing approval") from exc

    def has_applied_locked(self, request_id: str) -> bool:
        return self._operation_state_locked(request_id) in {
            "approval_applied", "approval_reconciled_confirmed",
            "human_approval_applied", "human_approval_reconciled_confirmed",
        }

    def has_rejected_locked(self, request_id: str) -> bool:
        return self._operation_state_locked(request_id) in {
            "human_rejected", "human_rejection_applied", "human_rejection_reconciled_confirmed",
        }

    def has_terminal_human_decision_locked(self, request_id: str) -> bool:
        return self._operation_state_locked(request_id) in {
            "human_rejected", "human_approval_applied",
            "human_approval_reconciled_confirmed", "human_approval_reconciled_not_applied",
            "human_rejection_applied", "human_rejection_reconciled_confirmed",
            "human_rejection_reconciled_not_applied",
        }

    def has_unresolved_rejection_locked(self, request_id: str) -> bool:
        """A Reject sent to CyberArk whose outcome is unknown: nothing else may be sent."""
        return self._operation_state_locked(request_id) in {
            "human_rejection_started", "human_rejection_uncertain",
        }

    def has_unresolved_approval_locked(self, request_id: str) -> bool:
        """Never retry an approval whose external outcome is not reconciled."""
        return self._operation_state_locked(request_id) in {
            "approval_started", "approval_failed", "approval_uncertain",
            "human_approval_started", "human_approval_uncertain",
        }

    def has_applied(self, request_id: str) -> bool:
        with self.locked():
            return self.has_applied_locked(request_id)

    @staticmethod
    def _parse_entry(line: str) -> dict:
        entry = json.loads(line)
        if not isinstance(entry, dict):
            raise ValueError("audit entry must be a JSON object")
        return entry

    def read(self, limit: int, offset: int) -> tuple[list[dict], int]:
        """Các quyết định, mới nhất trước; trả (trang, tổng số quyết định). Bỏ qua
        ``OPERATIONAL_EVENTS``. Chưa có file = chưa có gì."""
        try:
            # Include lock acquisition in the guarded block: a bind-mounted /data
            # can be readable while still refusing creation of the .lock file.
            with self.locked():
                try:
                    with self._path.open(encoding="utf-8") as f:
                        # Validate every record (also off-page) so corruption remains visible.
                        total = sum(1 for _ in self._decisions(f))
                        stop = max(0, total - offset)
                        start = max(0, stop - limit)
                        f.seek(0)
                        page = [
                            entry for index, entry in enumerate(self._decisions(f))
                            if start <= index < stop
                        ]
                except FileNotFoundError:
                    return [], 0
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise RuntimeError("audit log unavailable") from exc
        page.reverse()
        return page, total

    @classmethod
    def _decisions(cls, lines) -> Iterator[dict]:
        for line in lines:
            if line.strip():
                entry = cls._parse_entry(line)
                if entry.get("event") not in OPERATIONAL_EVENTS:
                    yield entry
