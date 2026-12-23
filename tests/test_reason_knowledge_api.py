"""API contract of the "Dữ liệu lý do AI" routes on the approver (mutations, errors, classify)."""
from dataclasses import replace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ai_review import AIReviewer, LiteLLMAIReviewer
from app.config import Settings
from app.main import app, get_reason_classifier, get_reason_knowledge_store, get_settings
from app.models import ReasonClassification
from app.reason_knowledge import ReasonKnowledgeStore

KEY = "k" * 24
REASON_KEY = "r" * 24
READ = {"X-API-Key": KEY}
ADMIN = {**READ, "X-Reason-Admin-Key": REASON_KEY, "X-Actor": "sec.admin"}
ITEM_KEYS = {"id", "reason_text", "category", "guidance", "enabled", "created_at", "updated_at"}
RECORD = {"reason_text": "Restart nginx after timeout", "category": "incident", "guidance": ""}


class FakeClassifier(AIReviewer):
    def __init__(self, result: ReasonClassification):
        self.result = result
        self.seen: list[tuple[str, list[str]]] = []

    def review(self, *args, **kwargs):  # pragma: no cover - not used by these routes
        raise AssertionError("classification must not run an approval review")

    def classify_reason(self, reason_text, reason_knowledge):
        self.seen.append((reason_text, [item.id for item in reason_knowledge]))
        return self.result


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        "https://pvwa", "u", "p", "https://its", "t", ZoneInfo("Asia/Ho_Chi_Minh"),
        240, frozenset(), frozenset(), str(tmp_path / "audit.jsonl"), KEY,
        reason_knowledge_path=str(tmp_path / "reasons.db"),
        reason_knowledge_audit_path=str(tmp_path / "reasons.audit.jsonl"),
        reason_knowledge_admin_api_key=REASON_KEY,
    )
    store = ReasonKnowledgeStore(settings.reason_knowledge_path, settings.reason_knowledge_audit_path)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_reason_knowledge_store] = lambda: store
    c = TestClient(app)
    c.settings, c.store, c.audit = settings, store, tmp_path / "reasons.audit.jsonl"
    yield c
    app.dependency_overrides.clear()


def create(client, **fields):
    response = client.post("/reason-knowledge", headers=ADMIN, json={**RECORD, **fields})
    assert response.status_code == 201, response.text
    return response.json()


# --- access ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/reason-knowledge", RECORD),
        ("PATCH", "/reason-knowledge/rk-aaaaaaaa", {"guidance": "x"}),
        ("DELETE", "/reason-knowledge/rk-aaaaaaaa", None),
    ],
)
def test_mutations_need_the_api_key_and_the_reason_admin_key(client, method, path, body):
    assert client.request(method, path, json=body).status_code == 401
    assert client.request(method, path, json=body, headers=READ).status_code == 403
    wrong = {**READ, "X-Reason-Admin-Key": "x" * 24}
    assert client.request(method, path, json=body, headers=wrong).status_code == 403
    assert client.store.page(include_disabled=True)[1] == 0
    assert not client.audit.exists()


def test_a_placeholder_admin_key_refuses_mutations_in_production(client):
    settings = replace(client.settings, reason_knowledge_admin_api_key="change-me")
    app.dependency_overrides[get_settings] = lambda: settings
    headers = {**READ, "X-Reason-Admin-Key": "change-me"}
    response = client.post("/reason-knowledge", headers=headers, json=RECORD)
    assert response.status_code == 503
    assert "change-me" not in response.text


@pytest.mark.parametrize(
    "path",
    ["/reason-knowledge", "/reason-knowledge/feedback"],
)
def test_reads_and_classify_need_only_the_api_key(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers=READ).status_code == 200


# --- list --------------------------------------------------------------------------------


def test_empty_list_is_200_not_404(client):
    response = client.get("/reason-knowledge", headers=READ)
    assert response.status_code == 200
    assert response.json() == {"total": 0, "items": []}
    assert client.get("/reason-knowledge/feedback", headers=READ).json() == {"total": 0, "items": []}


@pytest.mark.parametrize(
    "query",
    ["limit=0", "limit=101", "offset=-1", "search=" + "s" * 201, "category=" + "c" * 101],
)
def test_list_rejects_out_of_range_queries(client, query):
    assert client.get("/reason-knowledge?" + query, headers=READ).status_code == 422


def test_list_returns_only_the_contract_fields_and_pages(client):
    for i in range(3):
        create(client, reason_text=f"Restart service {i} after timeout")
    body = client.get("/reason-knowledge?limit=2&offset=2", headers=READ).json()
    assert body["total"] == 3 and len(body["items"]) == 1
    assert set(body["items"][0]) == ITEM_KEYS
    assert client.get("/reason-knowledge?offset=50", headers=READ).json() == {"total": 3, "items": []}


# --- create / update / disable -----------------------------------------------------------


def test_create_trims_returns_the_full_item_and_audits(client):
    item = create(client, reason_text="  Restart nginx after timeout  ", category=" incident ", guidance=" g ")
    assert set(item) == ITEM_KEYS
    assert (item["reason_text"], item["category"], item["guidance"], item["enabled"]) == (
        "Restart nginx after timeout", "incident", "g", True,
    )
    assert item["id"].startswith("rk-")
    assert '"actor": "unverified:sec.admin"' in client.audit.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "body",
    [
        {**RECORD, "reason_text": "123456789"},           # too short for the schema
        {**RECORD, "reason_text": " " * 12},              # long enough only before trim
        {**RECORD, "category": ""},
        {**RECORD, "category": "c" * 101},
        {**RECORD, "guidance": "g" * 2001},
        {"category": "incident"},
    ],
)
def test_create_rejects_invalid_bodies_with_422(client, body):
    assert client.post("/reason-knowledge", headers=ADMIN, json=body).status_code == 422
    assert client.store.page(include_disabled=True)[1] == 0


def test_create_duplicate_after_folding_is_409(client):
    create(client)
    response = client.post(
        "/reason-knowledge", headers=ADMIN,
        json={**RECORD, "reason_text": " RESTART  nginx after timeout ", "category": "INCIDENT"},
    )
    assert response.status_code == 409


def test_update_changes_only_text_fields_and_maps_errors(client):
    item = create(client)
    other = create(client, reason_text="Deploy application after approval", category="deployment")

    response = client.patch(
        f"/reason-knowledge/{item['id']}", headers=ADMIN,
        json={"guidance": "Cần mã CR", "enabled": False, "id": "rk-hijacked1", "created_at": "2000-01-01"},
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["id"], body["enabled"], body["created_at"]) == (item["id"], True, item["created_at"])
    assert body["guidance"] == "Cần mã CR" and body["updated_at"] >= item["updated_at"]

    dup = client.patch(f"/reason-knowledge/{other['id']}", headers=ADMIN,
                       json={"reason_text": RECORD["reason_text"], "category": "incident"})
    assert dup.status_code == 409
    assert client.patch(f"/reason-knowledge/{item['id']}", headers=ADMIN,
                        json={"reason_text": "short"}).status_code == 422
    assert client.patch("/reason-knowledge/rk-missing01", headers=ADMIN,
                        json={"guidance": "x"}).status_code == 404


def test_disable_is_soft_idempotent_and_404_for_unknown_ids(client):
    item = create(client)
    first = client.delete(f"/reason-knowledge/{item['id']}", headers=ADMIN)
    again = client.delete(f"/reason-knowledge/{item['id']}", headers=ADMIN)
    assert first.status_code == again.status_code == 200
    assert first.json()["enabled"] is False and again.json() == first.json()
    assert client.get("/reason-knowledge", headers=READ).json()["total"] == 0
    assert client.get("/reason-knowledge?include_disabled=true", headers=READ).json()["total"] == 1
    assert client.delete("/reason-knowledge/rk-missing01", headers=ADMIN).status_code == 404


@pytest.mark.parametrize(
    "record_id",
    ["rk-short", "abc-aaaaaaaaaa", "rk-aaaaaaaa%2F..%2F..%2Fetc", "rk-aaaaaaaa.db", "rk-" + "a" * 65],
)
def test_record_ids_outside_the_opaque_format_never_reach_the_store(client, record_id):
    item = create(client)
    for method in ("PATCH", "DELETE"):
        response = client.request(method, f"/reason-knowledge/{record_id}", headers=ADMIN, json={"guidance": "x"})
        assert response.status_code in (404, 405, 422), (method, record_id, response.status_code)
    assert client.store.list_active()[0].id == item["id"]


def test_store_failure_is_503_without_internal_detail(client, tmp_path):
    broken = tmp_path / "broken.db"
    broken.write_text("not-json", encoding="utf-8")
    store = ReasonKnowledgeStore(str(broken))
    app.dependency_overrides[get_reason_knowledge_store] = lambda: store
    for method, path, body in (
        ("GET", "/reason-knowledge", None),
        ("POST", "/reason-knowledge", RECORD),
        ("POST", "/reason-knowledge/classify", {"reason_text": "Restart nginx"}),
        ("GET", "/reason-knowledge/feedback", None),
    ):
        response = client.request(method, path, headers=ADMIN, json=body)
        assert response.status_code == 503, (method, path)
        assert "broken.db" not in response.text and "Traceback" not in response.text


# --- classify ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "result",
    [
        ReasonClassification("completed", "incident", None, "high", "Khớp mẫu timeout", "model-x"),
        ReasonClassification("disabled"),
        ReasonClassification("misconfigured", error_code="AI_REVIEW_CONFIG_MISSING"),
        ReasonClassification("unavailable", model="model-x", error_code="TimeoutException"),
    ],
    ids=lambda r: r.status,
)
def test_classify_returns_every_status_in_the_contract_and_writes_nothing(client, result):
    fake = FakeClassifier(result)
    app.dependency_overrides[get_reason_classifier] = lambda: fake
    response = client.post("/reason-knowledge/classify", headers=READ,
                           json={"reason_text": "  Restart nginx after timeout  "})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == result.status
    assert body["confidence"] in {"high", "medium", "low", "uncertain"}
    assert isinstance(body["explanation"], str)
    if result.status != "completed":
        assert body["category"] is None and body["matched_knowledge_id"] is None
    assert fake.seen[0][0] == "Restart nginx after timeout"
    assert client.store.page(include_disabled=True)[1] == 0  # free text is not stored
    assert not client.audit.exists()


def test_classify_only_offers_active_knowledge_to_the_classifier(client):
    kept = create(client)
    gone = create(client, reason_text="Restart redis after timeout")
    client.delete(f"/reason-knowledge/{gone['id']}", headers=ADMIN)
    fake = FakeClassifier(ReasonClassification("disabled"))
    app.dependency_overrides[get_reason_classifier] = lambda: fake
    client.post("/reason-knowledge/classify", headers=READ, json={"reason_text": "Restart redis"})
    assert fake.seen[0][1] == [kept["id"]]


@pytest.mark.parametrize("text", ["", "x" * 2001])
def test_classify_validates_the_input(client, text):
    assert client.post("/reason-knowledge/classify", headers=READ, json={"reason_text": text}).status_code == 422


@pytest.mark.parametrize(
    ("changes", "status"),
    [({"ai_review_enabled": False}, "disabled"), ({"ai_review_enabled": True}, "misconfigured")],
)
def test_classifier_status_follows_the_ai_settings(client, changes, status):
    settings = replace(client.settings, **changes)
    app.dependency_overrides[get_settings] = lambda: settings
    body = client.post("/reason-knowledge/classify", headers=READ, json={"reason_text": "Restart nginx"}).json()
    assert body["status"] == status and body["category"] is None


def _llm(content: str):
    response = Mock(status_code=200)
    response.json.return_value = {"choices": [{"message": {"content": content}}]}
    response.raise_for_status.return_value = None
    return response


def test_llm_naming_a_disabled_record_is_unavailable_not_completed(client):
    gone = create(client, reason_text="Restart redis after timeout")
    create(client)
    client.delete(f"/reason-knowledge/{gone['id']}", headers=ADMIN)
    reviewer = LiteLLMAIReviewer("key", "model-x", "https://litellm.abbank.vn")
    app.dependency_overrides[get_reason_classifier] = lambda: reviewer
    content = (
        '{"fit_assessment":"uncertain","category":"incident","matched_knowledge_id":"'
        + gone["id"]
        + '","confidence":"high","explanation":"x"}'
    )
    with patch("app.ai_review.httpx.post", return_value=_llm(content)):
        body = client.post("/reason-knowledge/classify", headers=READ, json={"reason_text": "Restart redis"}).json()
    assert body["status"] == "unavailable" and body["matched_knowledge_id"] is None


def test_llm_timeout_is_unavailable_with_a_stable_code_and_no_secret(client, monkeypatch):
    monkeypatch.setattr("app.ai_review._RETRY_ATTEMPTS", 1)
    reviewer = LiteLLMAIReviewer("sk-very-secret-key", "model-x", "https://litellm.abbank.vn")
    app.dependency_overrides[get_reason_classifier] = lambda: reviewer
    with patch("app.ai_review.httpx.post", side_effect=httpx.ReadTimeout("timed out sk-very-secret-key")):
        response = client.post("/reason-knowledge/classify", headers=READ, json={"reason_text": "Restart nginx"})
    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "unavailable" and body["error_code"] == "ReadTimeout"
    assert body["category"] is None
    assert "sk-very-secret-key" not in response.text


# --- feedback ----------------------------------------------------------------------------


def test_feedback_normalizes_blanks_requires_detail_when_incorrect_and_pages_newest_first(client):
    bad = {"reason_text": "Restart nginx", "feedback": "incorrect", "actual_category": "  ", "comment": ""}
    assert client.post("/reason-knowledge/feedback", headers=ADMIN, json=bad).status_code == 422
    assert client.post("/reason-knowledge/feedback", headers=ADMIN,
                       json={"reason_text": "Restart nginx", "feedback": "maybe"}).status_code == 422

    first = client.post("/reason-knowledge/feedback", headers=ADMIN, json={
        "reason_text": "Restart nginx", "feedback": "correct", "reason_id": " ",
        "predicted_category": "incident", "actual_category": "", "comment": "",
    })
    assert first.status_code == 201
    body = first.json()
    assert (body["reason_id"], body["actual_category"], body["comment"]) == (None, None, None)
    assert body["actor"].endswith("sec.admin")

    second = client.post("/reason-knowledge/feedback", headers={**ADMIN, "X-Actor": "op<x>"}, json={
        "reason_text": "Restart nginx", "feedback": "incorrect", "comment": "Sai nhóm",
    }).json()
    page = client.get("/reason-knowledge/feedback?limit=1", headers=READ).json()
    assert page["total"] == 2 and [i["id"] for i in page["items"]] == [second["id"]]
    assert second["actor"] == "unverified:opx"
    assert client.get("/reason-knowledge/feedback?limit=101", headers=READ).status_code == 422
