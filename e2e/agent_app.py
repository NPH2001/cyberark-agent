"""The real CyberArk Agent app for the E2E run, with a scripted reason classifier.

Only ``get_reason_classifier`` is replaced: the approver accepts an LLM only over HTTPS on an
allowlisted host, so a browser run cannot point it at a local fake. Everything else (routes,
store, validation, approval policy, AI Review switched off) is ``app.main:app`` unchanged.

The script lives in ``$E2E_CLASSIFIER_FILE`` (JSON) and is re-read on every call::

    {"queue": ["unavailable"], "default": "completed"}

Each call takes the next status from ``queue``, then ``default``. No file means ``disabled``,
which is what the agent answers with AI switched off. A ``completed`` answer picks the active
example sharing the most words with the reason, like a model choosing from the list it was
given; with no shared word it answers ``completed`` with no category and ``uncertain``.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from app.ai_review import AIReviewer
from app.main import app, get_reason_classifier
from app.models import ReasonClassification

MODEL = "e2e-scripted"
_WORD = re.compile(r"\w+", re.UNICODE)


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.casefold()) if len(w) > 2}


class ScriptedClassifier(AIReviewer):
    def __init__(self, script: Path) -> None:
        self._script = script

    def review(self, *args, **kwargs):  # pragma: no cover - AI Review stays off in E2E
        raise AssertionError("the E2E classifier never reviews approvals")

    def _next_status(self) -> str:
        if not self._script.exists():
            return "disabled"
        data = json.loads(self._script.read_text(encoding="utf-8"))
        queue = list(data.get("queue", []))
        status = queue.pop(0) if queue else data.get("default", "completed")
        data["queue"] = queue
        data["calls"] = int(data.get("calls", 0)) + 1
        self._script.write_text(json.dumps(data), encoding="utf-8")
        return status

    def classify_reason(self, reason_text, reason_knowledge):
        status = self._next_status()
        if status == "unavailable":
            return ReasonClassification("unavailable", model=MODEL, error_code="ReadTimeout")
        if status == "misconfigured":
            return ReasonClassification("misconfigured", error_code="AI_REVIEW_CONFIG_MISSING")
        if status != "completed":
            return ReasonClassification("disabled")
        wanted = _words(reason_text)
        scored = sorted(
            ((len(wanted & _words(item.reason_text)), item) for item in reason_knowledge if item.enabled),
            key=lambda pair: pair[0],
            reverse=True,
        )
        if not scored or scored[0][0] == 0:
            return ReasonClassification(
                "completed", confidence="uncertain", explanation="Không khớp mẫu nào", model=MODEL
            )
        best = scored[0][1]
        return ReasonClassification(
            "completed",
            category=best.category,
            matched_knowledge_id=best.id,
            confidence="high",
            explanation=f"Khớp mẫu: {best.reason_text}",
            model=MODEL,
        )


_classifier = ScriptedClassifier(Path(os.environ["E2E_CLASSIFIER_FILE"]))
app.dependency_overrides[get_reason_classifier] = lambda: _classifier
