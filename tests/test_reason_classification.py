from unittest.mock import Mock, patch

from app.ai_review import LiteLLMAIReviewer
from app.models import ReasonKnowledge

KNOWLEDGE = [ReasonKnowledge("rk-1", "restart nginx service after connection timeout", "incident")]


def test_reason_classification_accepts_only_known_reference_values():
    response = Mock(status_code=200)
    response.json.return_value = {
        "choices": [{"message": {"content": '{"fit_assessment":"meets_requirements",'
            '"category":"incident","matched_knowledge_id":"rk-1",'
            '"confidence":"high","explanation":"Khớp với sự cố timeout"}'}}]
    }
    response.raise_for_status.return_value = None
    with patch("app.ai_review.httpx.post", return_value=response):
        result = LiteLLMAIReviewer("key", "model", "https://litellm.abbank.vn").classify_reason(
            "restart nginx service after connection timeout", KNOWLEDGE
        )
    assert result.status == "completed"
    assert result.category == "incident"
    assert result.fit_assessment == "meets_requirements"
    assert result.policy_passed is True
    assert result.matched_knowledge_id == "rk-1"


def test_reason_classification_rejects_unknown_category():
    response = Mock(status_code=200)
    response.json.return_value = {
        "choices": [{"message": {"content": '{"fit_assessment":"uncertain","category":"unknown",'
            '"matched_knowledge_id":null,"confidence":"high","explanation":"x"}'}}]
    }
    response.raise_for_status.return_value = None
    with patch("app.ai_review.httpx.post", return_value=response):
        result = LiteLLMAIReviewer("key", "model", "https://litellm.abbank.vn").classify_reason(
            "some reason", KNOWLEDGE
        )
    assert result.status == "unavailable"
    assert result.error_code == "ValueError"
