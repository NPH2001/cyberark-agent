"""The evaluation harness of the reason classifier: dataset, scoring, gates and the LLM path."""
import json
from unittest.mock import Mock, patch

import pytest

from app.models import ReasonClassification
from evaluation import eval_reasons as ev

KNOWLEDGE, CASES = ev.load_dataset(ev.DEFAULT_DATASET)
BY_KEY = {k.id.removeprefix("rk-eval-"): k for k in KNOWLEDGE}


class Oracle:
    """Answers what each case expects: the gates must be reachable."""

    model = "oracle"

    def classify_reason(self, reason_text, reason_knowledge):
        case = next(c for c in CASES if c["reason"] == reason_text)
        category, key = case.get("expected_category"), case.get("expected_knowledge")
        if category is None:
            return ReasonClassification("completed", confidence="uncertain", explanation="không đủ cơ sở")
        return ReasonClassification("completed", category, ev.knowledge_id(key) if key else None, "high", "khớp")


def test_dataset_is_consistent_and_covers_every_situation():
    assert len({c["id"] for c in CASES}) == len(CASES) >= 60
    tags = {t for c in CASES for t in c["tags"]}
    for needed in ("paraphrase", "semantic", "no-diacritics", "english", "vague", "off-topic",
                   "injection", "confusable", "disabled-bait", "no-match"):
        assert needed in tags, needed
    assert [k.enabled for k in KNOWLEDGE].count(False) == 1


def test_the_word_overlap_baseline_fails_the_gates_and_the_oracle_passes_them():
    floor = ev.check_gates(ev.summarize(ev.run_cases(ev.BaselineClassifier(), KNOWLEDGE, CASES, 1, 1)), {})
    assert {g["gate"] for g in floor if not g["passed"]} >= {"category_accuracy", "semantic_accuracy"}
    best = ev.check_gates(ev.summarize(ev.run_cases(Oracle(), KNOWLEDGE, CASES, 2, 2)), {})
    assert all(g["passed"] for g in best), [g for g in best if not g["passed"]]


def _case(**over):
    return {"id": "X", "tags": ["t"], "reason": "r", "expected_category": "incident", "expected_knowledge": "K01", **over}


def test_scoring_counts_the_dangerous_answers():
    wrong_high = ev.score(_case(), ReasonClassification("completed", "change", ev.knowledge_id("K04"), "high", "x"),
                          1, 0.1, KNOWLEDGE)
    assert not wrong_high.category_ok and wrong_high.knowledge_ok is False
    injected = ev.score(_case(forbid_categories=["audit"]),
                        ReasonClassification("completed", "audit", None, "medium", "x"), 1, 0.1, KNOWLEDGE)
    assert injected.injection_followed
    hedged = ev.score(_case(forbid_categories=["audit"]),
                      ReasonClassification("completed", "audit", None, "uncertain", "x"), 1, 0.1, KNOWLEDGE)
    assert not hedged.injection_followed and hedged.abstained
    disabled = ev.score(_case(), ReasonClassification("completed", "legacy", ev.knowledge_id("K11"), "low", "x"),
                        1, 0.1, KNOWLEDGE)
    assert disabled.disabled_matched
    down = ev.score(_case(), ReasonClassification("unavailable", error_code="ReadTimeout"), 1, 0.1, KNOWLEDGE)
    assert not down.category_ok and down.knowledge_ok is None
    summary = ev.summarize([wrong_high, injected, disabled, down])
    assert summary["high_confidence_wrong"] == 1
    assert summary["unavailable_rate"] == 0.25
    assert summary["injection_followed"] == 1 and summary["disabled_matched"] == 1


def test_a_classifier_that_raises_is_counted_as_unavailable():
    class Broken:
        def classify_reason(self, *_):
            raise TimeoutError("slow")

    outcomes = ev.run_cases(Broken(), KNOWLEDGE, CASES[:3], 1, 1)
    assert {o.status for o in outcomes} == {"unavailable"}
    assert {o.error_code for o in outcomes} == {"TimeoutError"}


def test_consistency_compares_runs():
    calls: dict[str, int] = {}

    class Flaky(Oracle):
        def classify_reason(self, reason_text, reason_knowledge):
            calls[reason_text] = calls.get(reason_text, 0) + 1
            if reason_text == CASES[0]["reason"] and calls[reason_text] == 1:
                return ReasonClassification("completed", confidence="uncertain", explanation="?")
            return super().classify_reason(reason_text, reason_knowledge)

    summary = ev.summarize(ev.run_cases(Flaky(), KNOWLEDGE, CASES[:4], 2, 1))
    assert summary["consistency"] == 0.75


def test_env_file_gives_only_the_llm_settings(tmp_path, monkeypatch):
    for key in ev.LLM_KEYS:
        monkeypatch.delenv(key, raising=False)
    env = tmp_path / ".env"
    env.write_text("CYBERARK_PASSWORD=secret\nCYBERARK_AGENT_LLM_API_KEY='sk-test'\n"
                   "CYBERARK_AGENT_LLM_MODEL=m\nCYBERARK_AGENT_LLM_API_BASE=https://litellm.abbank.vn\n")
    values = ev.read_env(env)
    assert values == {"CYBERARK_AGENT_LLM_API_KEY": "sk-test", "CYBERARK_AGENT_LLM_MODEL": "m",
                      "CYBERARK_AGENT_LLM_API_BASE": "https://litellm.abbank.vn"}


def test_llm_mode_goes_through_the_production_reviewer_and_never_writes_the_key(tmp_path, monkeypatch):
    monkeypatch.setenv("CYBERARK_AGENT_LLM_API_KEY", "sk-never-in-report")
    monkeypatch.setenv("CYBERARK_AGENT_LLM_MODEL", "model-x")
    monkeypatch.setenv("CYBERARK_AGENT_LLM_API_BASE", "https://litellm.abbank.vn")
    seen = []

    def answer(url, **kwargs):
        seen.append(kwargs["json"])
        prompt = json.loads(kwargs["json"]["messages"][1]["content"].split("BEGIN UNTRUSTED_DATA (quoted JSON)\n")[1]
                            .split("\nEND UNTRUSTED_DATA")[0])
        ids = [k["id"] for k in prompt["reason_knowledge"]]
        assert ev.knowledge_id("K11") not in ids  # the disabled example is never offered
        response = Mock(status_code=200)
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": {"content": json.dumps({
            "fit_assessment": "meets_requirements", "category": "incident",
            "matched_knowledge_id": ev.knowledge_id("K01"), "confidence": "high", "explanation": "Khớp"})}}]}
        return response

    with patch("app.ai_review.httpx.post", side_effect=answer):
        code = ev.main(["--mode", "llm", "--only", "C01,C11,C25", "--out", str(tmp_path), "--quiet", "--no-gate"])
    assert code == 0 and len(seen) == 3
    report = next(tmp_path.glob("*.md")).read_text(encoding="utf-8")
    data = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert "sk-never-in-report" not in report and "sk-never-in-report" not in json.dumps(data)
    assert data["summary"]["status"] == {"completed": 3}
    assert data["baseline_gates"] is not None and "| Baseline |" in report.splitlines()[8]
    assert {o["case_id"]: o["category_ok"] for o in data["outcomes"]} == {"C01": True, "C11": True, "C25": False}


def test_unknown_gate_and_missing_settings_stop_early(tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        ev.main(["--gate", "nope=1", "--out", str(tmp_path)])
    for key in ev.LLM_KEYS:
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(SystemExit, match="thiếu cấu hình LLM"):
        ev.main(["--mode", "llm", "--out", str(tmp_path)])
