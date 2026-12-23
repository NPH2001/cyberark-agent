from datetime import UTC, datetime
from unittest.mock import Mock, patch

import httpx
import pytest

from app.ai_review import LiteLLMAIReviewer, MisconfiguredAIReviewer
from app.models import AccessRequest, CheckResult, ReasonKnowledge

REQUEST = AccessRequest(
    "req-1", "alice", "App_Safe", "svc_app",
    "restart service nginx do lỗi timeout port 443 để xử lý sự cố",
    datetime(2026, 1, 1, 8, tzinfo=UTC),
    datetime(2026, 1, 1, 9, tzinfo=UTC),
    "Pending",
)
CHECKS = [
    CheckResult("eligibility", True, "đạt", code="ELIGIBLE"),
    CheckResult("reason", False, "thiếu thao tác", code="REASON_INCOMPLETE"),
]


def test_ai_review_explains_each_check_and_keeps_policy_result_authoritative():
    response = Mock(status_code=200)
    response.json.return_value = {
        "choices": [{"message": {"content": '{"verdict":"meets_requirements",'
            '"summary":"x","recommendation":"y","items":['
            '{"check_name":"eligibility","assessment":"pass","explanation":"đủ"},'
            '{"check_name":"reason","assessment":"pass","explanation":"thiếu thao tác"}]}'}}]
    }
    response.raise_for_status.return_value = None

    with patch("app.ai_review.httpx.post", return_value=response) as post:
        review = LiteLLMAIReviewer("key", "gpt-5.6-luna", "https://litellm.abbank.vn").review(
            REQUEST, CHECKS, None,
            [ReasonKnowledge("rk-1", "restart service nginx do lỗi timeout port 443", "incident")],
        )

    assert review.status == "completed"
    assert review.verdict == "does_not_meet_requirements"
    assert {item.check_name for item in review.items} == {"eligibility", "reason"}
    assert {item.check_name: item.assessment for item in review.items} == {
        "eligibility": "pass", "reason": "fail",
    }
    assert post.call_args.args[0] == "https://litellm.abbank.vn/v1/chat/completions"
    user_content = post.call_args.kwargs["json"]["messages"][1]["content"]
    assert "BEGIN UNTRUSTED_DATA" in user_content
    assert "restart service nginx" in user_content


def test_ai_review_rejects_untrusted_endpoint():
    with pytest.raises(ValueError, match="approved HTTPS gateway"):
        LiteLLMAIReviewer("key", "model", "http://untrusted.example")
    with pytest.raises(ValueError, match="approved HTTPS gateway"):
        LiteLLMAIReviewer("key", "model", "https://key@litellm.abbank.vn")
    with pytest.raises(ValueError, match="approved HTTPS gateway"):
        LiteLLMAIReviewer("key", "model", "https://litellm.abbank.vn:8443")
    with pytest.raises(ValueError, match="timeout must be positive"):
        LiteLLMAIReviewer("key", "model", "https://litellm.abbank.vn", timeout=0)


def test_misconfigured_ai_reviewer_is_visible_to_operator():
    review = MisconfiguredAIReviewer().review(REQUEST, CHECKS, None)
    assert review.status == "misconfigured"
    assert review.error_code == "AI_REVIEW_CONFIG_MISSING"


def test_ai_review_normalizes_v1_and_full_endpoint_urls():
    with patch("app.ai_review.httpx.post"):
        for base, expected in (
            ("https://litellm.abbank.vn", "https://litellm.abbank.vn/v1/chat/completions"),
            ("https://litellm.abbank.vn/v1", "https://litellm.abbank.vn/v1/chat/completions"),
            (
                "https://litellm.abbank.vn/v1/chat/completions",
                "https://litellm.abbank.vn/v1/chat/completions",
            ),
        ):
            reviewer = LiteLLMAIReviewer("key", "model", base)
            assert reviewer._endpoint == expected


def test_ai_review_retries_transient_failure_then_succeeds():
    response = Mock(status_code=200)
    response.json.return_value = {
        "choices": [{"message": {"content": '{"verdict":"meets_requirements",'
            '"summary":"x","recommendation":"y","items":['
            '{"check_name":"eligibility","assessment":"pass","explanation":"đủ"},'
            '{"check_name":"reason","assessment":"pass","explanation":"đủ"}]}'}}]
    }
    response.raise_for_status.return_value = None
    with patch("app.ai_review.time.sleep"), patch(
        "app.ai_review.httpx.post", side_effect=[httpx.Response(503), response]
    ) as post:
        review = LiteLLMAIReviewer("key", "model", "https://litellm.abbank.vn").review(
            REQUEST, CHECKS, None
        )
    assert review.status == "completed"
    assert post.call_count == 2


def test_ai_review_retries_when_gateway_disconnects_before_response():
    response = Mock(status_code=200)
    response.json.return_value = {
        "choices": [{"message": {"content": '{"verdict":"meets_requirements",'
            '"summary":"x","recommendation":"y","items":['
            '{"check_name":"eligibility","assessment":"pass","explanation":"đủ"},'
            '{"check_name":"reason","assessment":"pass","explanation":"đủ"}]}'}}]
    }
    response.raise_for_status.return_value = None
    with patch("app.ai_review.time.sleep"), patch(
        "app.ai_review.httpx.post",
        side_effect=[httpx.RemoteProtocolError("Server disconnected without sending a response."), response],
    ) as post:
        review = LiteLLMAIReviewer("key", "model", "https://litellm.abbank.vn").review(
            REQUEST, CHECKS, None
        )
    assert review.status == "completed"
    assert post.call_count == 2


def test_ai_review_accepts_content_parts_and_fenced_json():
    text = ('```json\n{"verdict":"meets_requirements","summary":"x",'
            '"recommendation":"y","items":[{"check_name":"eligibility",'
            '"assessment":"pass","explanation":"đủ"},{"check_name":"reason",'
            '"assessment":"pass","explanation":"đủ"}]}\n```')
    response = Mock(status_code=200)
    response.json.return_value = {"choices": [{"message": {"content": [
        {"type": "text", "text": text},
    ]}}]}
    response.raise_for_status.return_value = None
    with patch("app.ai_review.httpx.post", return_value=response):
        review = LiteLLMAIReviewer("key", "model", "https://litellm.abbank.vn").review(
            REQUEST, [CheckResult("eligibility", True, "đạt"), CheckResult("reason", True, "đạt")], None
        )
    assert review.status == "completed"


def test_ai_review_rejects_truncated_response():
    response = Mock(status_code=200)
    response.json.return_value = {"choices": [{
        "finish_reason": "length", "message": {"content": "{}"},
    }]}
    response.raise_for_status.return_value = None
    with patch("app.ai_review.httpx.post", return_value=response):
        review = LiteLLMAIReviewer("key", "model", "https://litellm.abbank.vn").review(
            REQUEST, CHECKS, None
        )
    assert review.status == "unavailable"
    assert review.error_code == "ValueError"


def test_ai_review_rejects_duplicate_check_items():
    text = '{"verdict":"meets_requirements","summary":"x","recommendation":"y","items":['
    text += '{"check_name":"eligibility","assessment":"pass","explanation":"đủ"},'
    text += '{"check_name":"eligibility","assessment":"pass","explanation":"lặp"},'
    text += '{"check_name":"reason","assessment":"pass","explanation":"thiếu thao tác"}]}'
    response = Mock(status_code=200)
    response.json.return_value = {"choices": [{"message": {"content": text}}]}
    response.raise_for_status.return_value = None

    with patch("app.ai_review.httpx.post", return_value=response):
        review = LiteLLMAIReviewer("key", "gpt-5.6-luna", "https://litellm.abbank.vn").review(
            REQUEST, CHECKS, None
        )

    assert review.status == "unavailable"
    assert review.error_code == "ValueError"


def test_ai_review_failure_is_advisory_and_does_not_raise():
    with patch("app.ai_review.httpx.post", side_effect=TimeoutError):
        review = LiteLLMAIReviewer("key", "gpt-5.6-luna", "https://litellm.abbank.vn").review(
            REQUEST, CHECKS, None
        )

    assert review.status == "unavailable"
    assert review.verdict == "uncertain"
    assert review.error_code == "TimeoutError"


def test_ai_review_does_not_retry_non_transient_errors():
    with patch("app.ai_review.httpx.post", side_effect=ValueError("bad request")) as post:
        review = LiteLLMAIReviewer("key", "gpt-5.6-luna", "https://litellm.abbank.vn").review(
            REQUEST, CHECKS, None
        )

    assert review.status == "unavailable"
    assert review.error_code == "ValueError"
    assert post.call_count == 1
