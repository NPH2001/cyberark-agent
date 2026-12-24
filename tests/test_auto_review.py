"""Auto review: hàng đợi, phân bổ, thử lại, công tắc, ý kiến bổ sung và API."""
import threading
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.auto_review import (
    AUTO_ACTOR,
    AutoReviewConfig,
    AutoReviewer,
    AutoReviewStore,
    request_key,
)
from app.config import Settings
from app.main import app, get_auto_review_store, get_auto_reviewer, get_service, get_settings
from app.models import (
    AccessRequest,
    AIReview,
    CheckResult,
    Decision,
    ITSupportEvidence,
    Outcome,
    RetrievalState,
    ReviewEvidence,
)

NOW = datetime(2026, 12, 23, 3, 0, tzinfo=UTC)
KEY = "k" * 24
HEADERS = {"X-API-Key": KEY, "X-Actor": "alice"}


def req(rid: str, start_minutes: int = 60, reason: str = "CR-1 deploy") -> AccessRequest:
    start = NOW + timedelta(minutes=start_minutes)
    return AccessRequest(rid, "bob", "App_Safe", "svc", reason, start, start + timedelta(hours=1), "Pending")


def decision_for(r: AccessRequest, outcome: Outcome = Outcome.ESCALATE) -> Decision:
    d = Decision(r.id, outcome)
    d.checks.append(CheckResult("change_request", outcome is Outcome.APPROVE, "CR chưa duyệt"))
    d.evidence = ReviewEvidence(r, ITSupportEvidence("CR-1", RetrievalState.FOUND), NOW, "f" * 64)
    d.ai_review = AIReview("completed", "does_not_meet_requirements", "CR chưa duyệt", "Chờ CR")
    return d


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class FakeCyberArk:
    def __init__(self, *requests):
        self.pending = list(requests)
        self.fail_list = False

    def list_pending(self):
        if self.fail_list:
            raise ConnectionError("pvwa down")
        return list(self.pending)


class FakeEvaluate:
    def __init__(self):
        self.calls: list[str] = []
        self.fail: set[str] = set()
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.delay = 0.0

    def __call__(self, r: AccessRequest) -> Decision:
        with self.lock:
            self.calls.append(r.id)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            if r.id in self.fail:
                raise TimeoutError("llm timeout")
            return decision_for(r)
        finally:
            with self.lock:
                self.active -= 1


@pytest.fixture
def parts(tmp_path):
    store = AutoReviewStore(str(tmp_path / "auto.db"))
    cyberark = FakeCyberArk(req("1"))
    evaluate = FakeEvaluate()
    clock = Clock()
    config = AutoReviewConfig(concurrency=2, max_per_cycle=10, max_attempts=2, retry_base_seconds=60)
    reviewer = AutoReviewer(cyberark.list_pending, evaluate, store, config, clock=clock)
    return store, cyberark, evaluate, clock, reviewer


def test_new_request_is_evaluated_in_the_cycle_that_finds_it(parts):
    store, _, evaluate, _, reviewer = parts
    stats = reviewer.run_cycle()
    assert (stats.pending, stats.queued_new, stats.evaluated, stats.failed) == (1, 1, 1, 0)
    assert evaluate.calls == ["1"]
    item = store.get("1")
    assert item["state"] == "evaluated"
    assert item["outcome"] == "ESCALATE"
    assert item["ai_verdict"] == "does_not_meet_requirements"
    assert item["snapshot_fingerprint"] == "f" * 64
    assert item["reasons"] == ["change_request: CR chưa duyệt"]


def test_unchanged_request_is_not_evaluated_again(parts):
    _, _, evaluate, _, reviewer = parts
    reviewer.run_cycle()
    stats = reviewer.run_cycle()
    assert stats.evaluated == 0
    assert evaluate.calls == ["1"]


def test_changed_request_is_queued_and_evaluated_again(parts):
    store, cyberark, evaluate, _, reviewer = parts
    reviewer.run_cycle()
    cyberark.pending = [req("1", reason="CR-2 deploy")]
    stats = reviewer.run_cycle()
    assert stats.requeued == 1
    assert evaluate.calls == ["1", "1"]
    assert store.get("1")["reason"] == "CR-2 deploy"


def test_request_no_longer_pending_is_closed_and_reopened_if_back(parts):
    store, cyberark, evaluate, _, reviewer = parts
    reviewer.run_cycle()
    cyberark.pending = []
    assert reviewer.run_cycle().closed == 1
    assert store.get("1")["state"] == "closed"
    cyberark.pending = [req("1")]
    reviewer.run_cycle()
    assert store.get("1")["state"] == "evaluated"
    assert evaluate.calls == ["1", "1"]


def test_cycle_takes_earliest_start_first_within_the_budget(tmp_path):
    store = AutoReviewStore(str(tmp_path / "auto.db"))
    cyberark = FakeCyberArk(req("late", 300), req("soon", 5), req("mid", 60))
    evaluate = FakeEvaluate()
    reviewer = AutoReviewer(
        cyberark.list_pending, evaluate, store,
        AutoReviewConfig(concurrency=1, max_per_cycle=2), clock=Clock(),
    )
    assert reviewer.run_cycle().request_ids == ["soon", "mid"]
    assert store.get("late")["state"] == "queued"
    assert reviewer.run_cycle().request_ids == ["late"]


def test_evaluations_run_at_most_concurrency_at_a_time(tmp_path):
    store = AutoReviewStore(str(tmp_path / "auto.db"))
    cyberark = FakeCyberArk(*(req(str(i), i) for i in range(6)))
    evaluate = FakeEvaluate()
    evaluate.delay = 0.05
    reviewer = AutoReviewer(
        cyberark.list_pending, evaluate, store,
        AutoReviewConfig(concurrency=2, max_per_cycle=6), clock=Clock(),
    )
    assert reviewer.run_cycle().evaluated == 6
    assert evaluate.max_active == 2


def test_failed_evaluation_backs_off_then_fails_after_max_attempts(parts):
    store, _, evaluate, clock, reviewer = parts
    evaluate.fail = {"1"}
    assert reviewer.run_cycle().failed == 1
    item = store.get("1")
    assert (item["state"], item["attempts"], item["error_code"]) == ("queued", 1, "TimeoutError")
    assert reviewer.run_cycle().request_ids == []  # not due before the backoff
    clock.now = NOW + timedelta(seconds=61)
    reviewer.run_cycle()
    assert store.get("1")["state"] == "failed"
    clock.now = NOW + timedelta(hours=2)
    assert reviewer.run_cycle().request_ids == []  # failed waits for a person
    evaluate.fail = set()
    store.requeue("1", clock.now)
    reviewer.run_cycle()
    assert store.get("1")["state"] == "evaluated"


def test_retry_delay_doubles_and_is_capped():
    config = AutoReviewConfig(retry_base_seconds=60)
    assert [config.retry_delay(n) for n in (1, 2, 3)] == [60, 120, 240]
    assert config.retry_delay(20) == 3600


def test_listing_failure_is_recorded_and_changes_nothing(parts):
    store, cyberark, evaluate, _, reviewer = parts
    reviewer.run_cycle()
    cyberark.fail_list = True
    stats = reviewer.run_cycle()
    assert stats.error == "ConnectionError"
    assert store.get("1")["state"] == "evaluated"  # not closed on a failed scan
    assert reviewer.status()["last_cycle"]["error"] == "ConnectionError"
    assert evaluate.calls == ["1"]


def test_switch_is_persisted_with_actor_and_history(parts, tmp_path):
    store, cyberark, evaluate, clock, reviewer = parts
    assert reviewer.enabled is False
    reviewer.set_enabled(True, "unverified:alice")
    again = AutoReviewer(cyberark.list_pending, evaluate, store, reviewer.config, clock=clock)
    status = again.status()
    assert status["enabled"] is True
    assert status["changed_by"] == "unverified:alice"
    assert status["history"][0]["value"] == "1"


def test_default_enabled_applies_until_someone_flips_the_switch(parts):
    store, cyberark, evaluate, clock, _ = parts
    reviewer = AutoReviewer(
        cyberark.list_pending, evaluate, store, AutoReviewConfig(), default_enabled=True, clock=clock
    )
    assert reviewer.enabled is True
    reviewer.set_enabled(False, "unverified:alice")
    assert reviewer.enabled is False


def test_worker_runs_only_when_enabled_and_on_manual_trigger(tmp_path):
    store = AutoReviewStore(str(tmp_path / "auto.db"))
    cyberark = FakeCyberArk(req("1"))
    evaluate = FakeEvaluate()
    reviewer = AutoReviewer(
        cyberark.list_pending, evaluate, store, AutoReviewConfig(interval_seconds=3600)
    )
    reviewer.start()
    try:
        time.sleep(0.2)
        assert evaluate.calls == []  # off by default
        assert reviewer.trigger() is True
        _wait_for(lambda: store.counts()["evaluated"] == 1)
        cyberark.pending.append(req("2"))
        reviewer.set_enabled(True, "unverified:alice")  # wakes the worker right away
        _wait_for(lambda: store.counts()["evaluated"] == 2)
    finally:
        reviewer.stop()
    assert not reviewer.worker_alive
    assert store.get("1")["state"] == "evaluated"


def test_restart_requeues_interrupted_evaluations(parts):
    store, _, _, clock, reviewer = parts
    store.sync_pending([req("1")], clock.now)
    assert store.claim_due(10, clock.now) == ["1"]
    assert store.release_running(clock.now) == 1
    assert store.get("1")["state"] == "queued"


def test_result_is_dropped_when_request_changed_during_evaluation(parts):
    store, _, _, clock, _ = parts
    r = req("1")
    store.sync_pending([r], clock.now)
    store.claim_due(10, clock.now)
    changed = replace(r, reason="CR-9 other")
    assert store.save_result(changed, decision_for(changed), clock.now) is False
    assert store.get("1")["state"] == "running"


def test_request_key_follows_approval_fields_only():
    r = req("1")
    assert request_key(r) == request_key(replace(r, requester_full_name="Bob B"))
    assert request_key(r) != request_key(replace(r, safe="Other"))


def test_comments_are_listed_newest_first(parts):
    store, _, _, clock, reviewer = parts
    reviewer.run_cycle()
    store.add_comment("1", "  cần hỏi thêm owner  ", "unverified:alice", clock.now)
    store.add_comment("1", "owner đã xác nhận", "unverified:bob", clock.now + timedelta(minutes=1), "A" * 64)
    items, total = store.comments("1", 10, 0)
    assert total == 2
    assert [i["comment"] for i in items] == ["owner đã xác nhận", "cần hỏi thêm owner"]
    assert items[0]["snapshot_fingerprint"] == "a" * 64
    assert store.get("1")["comment_count"] == 2
    with pytest.raises(ValueError):
        store.add_comment("1", "   ", "unverified:alice", clock.now)


def test_config_bounds_are_enforced():
    with pytest.raises(ValueError):
        AutoReviewConfig(concurrency=0)
    with pytest.raises(ValueError):
        AutoReviewConfig(interval_seconds=1)


def test_unavailable_store_reports_runtime_error(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    store = AutoReviewStore(str(blocker / "auto.db"))
    assert store.available is False
    with pytest.raises(RuntimeError):
        store.counts()


def _wait_for(condition, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


# -- API ---------------------------------------------------------------------------------


class FakeService:
    #: Request có trên CyberArk; "8" có trên CyberArk nhưng chưa vào hàng đợi.
    KNOWN = frozenset({"7", "8"})

    def __init__(self):
        self.cyberark = FakeCyberArk(req("7"))
        self.evaluated: list[tuple[str, str]] = []

    def get_request(self, request_id):
        if request_id not in self.KNOWN:
            import httpx

            request = httpx.Request("GET", f"https://pvwa/IncomingRequests/{request_id}")
            raise httpx.HTTPStatusError(
                "not found", request=request, response=httpx.Response(404, request=request)
            )
        return req(request_id)

    def list_pending(self):
        return self.cyberark.list_pending()

    def evaluate(self, request_id, actor=""):
        self.evaluated.append((request_id, actor))
        return decision_for(req(request_id))


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        "https://pvwa", "u", "p", "https://its", "t", ZoneInfo("Asia/Ho_Chi_Minh"),
        240, frozenset(), frozenset(), str(tmp_path / "audit.jsonl"), KEY,
        auto_review_db_path=str(tmp_path / "auto.db"),
        ai_review_feedback_path=str(tmp_path / "feedback.db"),
    )
    svc = FakeService()
    store = AutoReviewStore(settings.auto_review_db_path)
    reviewer = AutoReviewer(
        svc.list_pending,
        lambda r: svc.evaluate(r.id, actor=AUTO_ACTOR),
        store,
        AutoReviewConfig(interval_seconds=3600),
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_service] = lambda: svc
    app.dependency_overrides[get_auto_review_store] = lambda: store
    app.dependency_overrides[get_auto_reviewer] = lambda: reviewer
    c = TestClient(app)
    c.svc, c.store, c.reviewer, c.settings = svc, store, reviewer, settings
    yield c
    reviewer.stop()
    app.dependency_overrides.clear()


def test_api_requires_key(client):
    assert client.get("/auto-review/status").status_code == 401
    assert client.put("/auto-review/enabled", json={"enabled": True}).status_code == 401
    assert client.post("/requests/7/comments", json={"comment": "x"}).status_code == 401


def test_api_toggle_records_actor(client):
    r = client.put("/auto-review/enabled", json={"enabled": True}, headers=HEADERS)
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is True
    assert body["changed_by"] == "unverified:alice"
    assert body["config"]["concurrency"] == 2
    assert client.get("/auto-review/status", headers=HEADERS).json()["enabled"] is True


def test_api_run_needs_a_live_worker(client):
    assert client.post("/auto-review/run", headers=HEADERS).status_code == 503
    client.reviewer.start()
    r = client.post("/auto-review/run", headers=HEADERS)
    assert r.status_code == 202
    _wait_for(lambda: client.store.counts()["evaluated"] == 1)
    assert client.svc.evaluated == [("7", AUTO_ACTOR)]


def test_api_items_and_requeue(client):
    client.reviewer.run_cycle()
    page = client.get("/auto-review/items", headers=HEADERS).json()
    assert page["total"] == 1
    assert page["items"][0]["ai_summary"] == "CR chưa duyệt"
    assert client.get("/auto-review/items?state=failed", headers=HEADERS).json()["total"] == 0
    assert client.get("/auto-review/items?state=bogus", headers=HEADERS).status_code == 422
    r = client.post("/auto-review/items/7/requeue", headers=HEADERS)
    assert r.status_code == 200 and r.json()["state"] == "queued"
    assert client.post("/auto-review/items/404/requeue", headers=HEADERS).status_code == 404
    client.svc.cyberark.pending = []
    client.reviewer.run_cycle()
    assert client.post("/auto-review/items/7/requeue", headers=HEADERS).status_code == 409


def test_api_items_page_is_dated_in_the_approver_clock(client):
    """generated_at lets a caller age evaluated_at without trusting its own clock."""
    client.reviewer.run_cycle()
    before = datetime.now(UTC)
    page = client.get("/auto-review/items", headers=HEADERS).json()
    generated = datetime.fromisoformat(page["generated_at"])
    assert generated.tzinfo is not None
    assert before <= generated <= datetime.now(UTC)
    assert datetime.fromisoformat(page["items"][0]["evaluated_at"]) <= generated


def test_api_comments(client):
    r = client.post(
        "/requests/7/comments", json={"comment": "Owner xác nhận qua điện thoại"}, headers=HEADERS
    )
    assert r.status_code == 201
    assert r.json()["actor"] == "unverified:alice"
    assert client.post("/requests/7/comments", json={"comment": "   "}, headers=HEADERS).status_code == 422
    bad = {"comment": "x", "snapshot_fingerprint": "zz"}
    assert client.post("/requests/7/comments", json=bad, headers=HEADERS).status_code == 422
    page = client.get("/requests/7/comments", headers=HEADERS).json()
    assert page["total"] == 1


def test_capabilities_reports_auto_review(client):
    body = client.get("/capabilities", headers=HEADERS).json()
    assert body["auto_review_enabled"] is True


def test_auto_review_never_approves_or_rejects(tmp_path):
    """The evaluation callback is the only thing the worker calls besides listing."""
    calls = []

    class Strict:
        def list_pending(self):
            return [req("1", reason="CR-1")]

        def __getattr__(self, name):
            calls.append(name)
            raise AssertionError(f"unexpected call {name}")

    strict = Strict()
    store = AutoReviewStore(str(tmp_path / "auto.db"))
    reviewer = AutoReviewer(
        strict.list_pending, lambda r: decision_for(r, Outcome.APPROVE), store, AutoReviewConfig()
    )
    reviewer.run_cycle()
    assert calls == []
    assert store.get("1")["outcome"] == "APPROVE"


# -- Lỗi "mềm" phải được thử lại (phản biện A1) ----------------------------------------
# Evaluator thật bắt lỗi ITSupport/AI và vẫn trả Decision, nên _evaluate_one không bao giờ
# thấy exception: kết quả "không lấy được dữ liệu" bị lưu evaluated và không bao giờ chạy lại.


class FlakyITSupport:
    def __init__(self):
        self.down = True
        self.calls = 0

    def get(self, cr_id):
        self.calls += 1
        if self.down:
            raise ConnectionError("itsupport down")
        return None  # NOT_FOUND: kết quả xác định, không phải lỗi tạm


class RaisingAIReviewer:
    def __init__(self):
        self.down = True

    def review(self, req, checks, change_request, knowledge):
        if self.down:
            raise TimeoutError("litellm timeout")
        return AIReview("completed", "uncertain", "ok", "ok")


def _real_reviewer(tmp_path, clock, itsupport, ai_reviewer=None, max_attempts=3):
    from app.evaluator import Evaluator

    evaluator = Evaluator(
        itsupport, clock, 240, frozenset(), frozenset({"approved"}), ai_reviewer=ai_reviewer
    )
    store = AutoReviewStore(str(tmp_path / "auto.db"))
    config = AutoReviewConfig(max_attempts=max_attempts, retry_base_seconds=60)
    reviewer = AutoReviewer(
        # CR_PATTERN cần mã CR >= 4 chữ số để evaluator gọi ITSupport.
        FakeCyberArk(req("1", reason="CR-1234 deploy hotfix")).list_pending, evaluator.evaluate,
        store, config, clock=clock,
    )
    return store, reviewer


def test_itsupport_outage_is_retried_not_stored_as_final(tmp_path):
    clock = Clock()
    itsupport = FlakyITSupport()
    store, reviewer = _real_reviewer(tmp_path, clock, itsupport)

    stats = reviewer.run_cycle()

    item = store.get("1")
    assert item["state"] == "queued", "CR_UNAVAILABLE là lỗi tạm, phải chờ thử lại"
    assert item["attempts"] == 1
    assert item["error_code"]
    assert stats.failed == 1 and stats.evaluated == 0

    itsupport.down = False
    clock.now = NOW + timedelta(seconds=61)
    reviewer.run_cycle()
    assert itsupport.calls == 2
    assert store.get("1")["state"] == "evaluated"


def test_ai_outage_is_retried_when_ai_review_is_enabled(tmp_path):
    clock = Clock()
    itsupport = FlakyITSupport()
    itsupport.down = False
    ai = RaisingAIReviewer()
    store, reviewer = _real_reviewer(tmp_path, clock, itsupport, ai_reviewer=ai)

    reviewer.run_cycle()

    item = store.get("1")
    assert item["state"] == "queued", "AI unavailable là lỗi tạm, phải chờ thử lại"
    assert item["attempts"] == 1

    ai.down = False
    clock.now = NOW + timedelta(seconds=61)
    reviewer.run_cycle()
    item = store.get("1")
    assert (item["state"], item["ai_status"]) == ("evaluated", "completed")


def test_persistent_soft_failure_ends_failed_after_max_attempts(tmp_path):
    clock = Clock()
    store, reviewer = _real_reviewer(tmp_path, clock, FlakyITSupport(), max_attempts=2)

    reviewer.run_cycle()
    clock.now = NOW + timedelta(seconds=61)
    reviewer.run_cycle()

    item = store.get("1")
    assert (item["state"], item["attempts"]) == ("failed", 2)


def test_disabled_ai_review_is_final_and_not_retried(tmp_path):
    # Chặn sửa quá tay: AI tắt (disabled) không phải lỗi, không được thử lại.
    clock = Clock()
    itsupport = FlakyITSupport()
    itsupport.down = False
    store, reviewer = _real_reviewer(tmp_path, clock, itsupport)

    reviewer.run_cycle()

    item = store.get("1")
    assert (item["state"], item["ai_status"]) == ("evaluated", "disabled")


# -- Request không được kẹt ở running (phản biện A3) ------------------------------------
# Lỗi store khi lưu kết quả lan qua pool.map, huỷ cả lượt; request đã claim nằm running tới
# lần khởi động lại sau (release_running chỉ chạy lúc start), requeue trả 409.


def _fail_once(monkeypatch, store, method: str, rid: str):
    original = getattr(store, method)
    state = {"failed": False}

    def flaky(r, *args, **kwargs):
        if r.id == rid and not state["failed"]:
            state["failed"] = True
            raise RuntimeError("auto review store is unavailable")
        return original(r, *args, **kwargs)

    monkeypatch.setattr(store, method, flaky)


def test_store_error_saving_one_result_does_not_strand_it_running(parts, monkeypatch):
    store, cyberark, evaluate, clock, reviewer = parts
    cyberark.pending = [req("1", 5), req("2", 10)]
    _fail_once(monkeypatch, store, "save_result", "1")

    stats = reviewer.run_cycle()

    assert store.get("1")["state"] != "running"
    assert store.get("2")["state"] == "evaluated"
    assert stats.evaluated == 1
    store.requeue("1", clock.now)  # không được 409 "request is running"


def test_store_outage_during_save_is_recovered_without_restart(parts, monkeypatch):
    # Cả save_result lẫn save_failure đều lỗi (store tạm mất); khi store trở lại, lượt sau
    # phải đánh giá lại request đó mà không cần khởi động lại process.
    store, _, evaluate, clock, reviewer = parts
    _fail_once(monkeypatch, store, "save_result", "1")
    _fail_once(monkeypatch, store, "save_failure", "1")

    reviewer.run_cycle()
    clock.now = NOW + timedelta(hours=1)
    reviewer.run_cycle()

    assert store.get("1")["state"] == "evaluated"
    assert evaluate.calls == ["1", "1"]


def test_evaluation_error_with_store_failure_does_not_strand_running(parts, monkeypatch):
    store, _, evaluate, clock, reviewer = parts
    evaluate.fail = {"1"}
    _fail_once(monkeypatch, store, "save_failure", "1")

    reviewer.run_cycle()

    assert store.get("1")["state"] != "running"


# -- Kết quả cũ phải hết hạn (phản biện A2) ---------------------------------------------
# request_key chỉ đổi theo APPROVAL_FIELDS, nhưng kết quả còn phụ thuộc thời điểm đánh giá
# (cửa sổ truy cập, giới hạn 24 giờ), trạng thái CR trên ITSupport, reason knowledge và AI.
# Hợp đồng: kết quả evaluated cũ hơn result_ttl_seconds (mặc định 30 phút) được đánh giá lại;
# failed vẫn chờ người bấm "Đánh giá lại" (test_failed_evaluation_backs_off... giữ điều đó).


def test_evaluated_result_is_refreshed_after_ttl(parts):
    store, _, evaluate, clock, reviewer = parts
    reviewer.run_cycle()

    clock.now = NOW + timedelta(hours=2)
    reviewer.run_cycle()

    assert evaluate.calls == ["1", "1"], "kết quả 2 giờ trước phải được đánh giá lại"
    assert store.get("1")["updated_at"] == clock.now.isoformat()


def test_evaluated_result_is_kept_within_ttl(parts):
    # Chặn sửa quá tay: không gọi lại LLM mỗi lượt cho request không đổi.
    _, _, evaluate, clock, reviewer = parts
    reviewer.run_cycle()

    clock.now = NOW + timedelta(minutes=1)
    reviewer.run_cycle()

    assert evaluate.calls == ["1"]


class NoCRITSupport:
    def get(self, cr_id):
        return None


def test_queue_shows_expired_window_once_time_has_passed(tmp_path):
    # Request vẫn pending trên CyberArk nhưng cửa sổ truy cập đã qua: hàng đợi không được
    # tiếp tục hiển thị kết quả tính lúc cửa sổ còn hiệu lực.
    from app.evaluator import Evaluator

    clock = Clock()
    evaluator = Evaluator(NoCRITSupport(), clock, 240, frozenset(), frozenset({"approved"}))
    store = AutoReviewStore(str(tmp_path / "auto.db"))
    reviewer = AutoReviewer(
        FakeCyberArk(req("1", 10, reason="deploy hotfix cho dịch vụ thanh toán")).list_pending,
        evaluator.evaluate, store, AutoReviewConfig(), clock=clock,
    )
    reviewer.run_cycle()
    assert not any("đã kết thúc" in r for r in store.get("1")["reasons"])

    clock.now = NOW + timedelta(hours=2)  # cửa sổ NOW+10' .. NOW+70' đã qua
    reviewer.run_cycle()

    assert any("đã kết thúc" in r for r in store.get("1")["reasons"])


# -- Đánh giá trên dữ liệu chi tiết, khớp với đường duyệt (phản biện A4) ------------------
# Trước đây auto review đánh giá object lấy từ IncomingRequests?onlywaiting=true. Giả định (cần xác
# minh với PVWA): danh sách thiếu AccountDetails.Properties so với endpoint chi tiết. Khi đó
# fingerprint trong hàng đợi lệch với fingerprint human-decision tính từ get_request.


class ListVsDetailCyberArk:
    def __init__(self):
        self.full = replace(
            req("1", reason="deploy hotfix cho dịch vụ thanh toán"),
            target_address="10.0.0.5", platform="WinServerLocal", policy_id="WinServer",
        )
        self.rejected: list[str] = []

    def list_pending(self):
        return [replace(self.full, target_address="", platform="", policy_id="")]

    def get_request(self, request_id):
        assert request_id == self.full.id
        return self.full

    def approve(self, request_id, comment):
        raise AssertionError("auto review must never approve")

    def reject(self, request_id, comment):
        self.rejected.append(request_id)


@pytest.fixture
def wired(tmp_path, monkeypatch):
    """ApprovalService + Evaluator thật, AutoReviewer dựng như app.main (get_auto_reviewer)."""
    from app.audit import AuditLog
    from app.evaluator import Evaluator
    from app.service import ApprovalService

    settings = Settings(
        "https://pvwa", "u", "p", "https://its", "t", ZoneInfo("Asia/Ho_Chi_Minh"),
        240, frozenset(), frozenset(), str(tmp_path / "audit.jsonl"), KEY,
        auto_review_db_path=str(tmp_path / "auto.db"),
    )
    cyberark = ListVsDetailCyberArk()
    clock = Clock()
    evaluator = Evaluator(NoCRITSupport(), clock, 240, frozenset(), frozenset({"approved"}))
    svc = ApprovalService(cyberark, evaluator, AuditLog(settings.audit_log_path))
    store = AutoReviewStore(settings.auto_review_db_path)
    monkeypatch.delattr(app.state, "auto_reviewer", raising=False)
    reviewer = get_auto_reviewer(settings, svc, store)
    yield cyberark, svc, store, reviewer
    reviewer.stop()
    monkeypatch.delattr(app.state, "auto_reviewer", raising=False)


def test_queue_fingerprint_matches_the_human_decision_review(wired):
    _, svc, store, reviewer = wired
    reviewer.run_cycle()

    queued = store.get("1")["snapshot_fingerprint"]
    assert queued == svc.review("1").evidence.snapshot_fingerprint


def test_reviewer_can_decide_with_the_queue_fingerprint(wired):
    from app.models import HumanAction

    _, svc, store, reviewer = wired
    reviewer.run_cycle()

    decision, _ = svc.submit_human_decision(
        "1", HumanAction.REJECT, store.get("1")["snapshot_fingerprint"], "không đủ căn cứ",
        "unverified:alice",
    )
    assert decision.status != "STALE_REVIEW"


# -- Nhiều worker dùng chung store (phản biện B5) ----------------------------------------
# Mỗi replica/worker uvicorn có AutoReviewer riêng nhưng chung file SQLite. Hiện chỉ có dòng
# tài liệu "chạy một replica": release_running (lúc start và đầu/cuối lượt) của worker này
# đưa request worker kia đang đánh giá về queued, nên request bị đánh giá trùng (tốn LLM,
# ghi audit hai lần). Hợp đồng: một worker không đụng tới đánh giá worker khác đang chạy;
# worker treo quá lâu thì worker khác được tiếp quản.


class GatedEvaluate:
    """Lần gọi đầu chặn tới khi ``release``; các lần sau trả ngay (để lỗi lộ ra, không treo)."""

    def __init__(self):
        self.calls: list[str] = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.lock = threading.Lock()

    def __call__(self, r: AccessRequest) -> Decision:
        with self.lock:
            self.calls.append(r.id)
            first = len(self.calls) == 1
        if first:
            self.started.set()
            assert self.release.wait(5), "test did not release the first evaluation"
        return decision_for(r)


def _two_workers(tmp_path, clock_a, clock_b):
    path = str(tmp_path / "auto.db")
    cyberark = FakeCyberArk(req("1"))
    evaluate = GatedEvaluate()
    config = AutoReviewConfig(interval_seconds=3600)
    a = AutoReviewer(cyberark.list_pending, evaluate, AutoReviewStore(path), config, clock=clock_a)
    b = AutoReviewer(cyberark.list_pending, evaluate, AutoReviewStore(path), config, clock=clock_b)
    return AutoReviewStore(path), evaluate, a, b


def _run_a_until_evaluating(a, evaluate) -> threading.Thread:
    thread = threading.Thread(target=a.run_cycle, name="worker-a")
    thread.start()
    assert evaluate.started.wait(3)
    return thread


def test_second_worker_cycle_does_not_evaluate_what_another_is_evaluating(tmp_path):
    clock = Clock()
    store, evaluate, a, b = _two_workers(tmp_path, clock, clock)
    thread = _run_a_until_evaluating(a, evaluate)
    try:
        stats_b = b.run_cycle()
    finally:
        evaluate.release.set()
        thread.join(5)

    assert evaluate.calls == ["1"], "request đang được worker A đánh giá bị worker B đánh giá trùng"
    assert stats_b.request_ids == []
    assert store.get("1")["state"] == "evaluated"


def test_second_worker_start_does_not_requeue_running_evaluations(tmp_path):
    clock = Clock()
    store, evaluate, a, b = _two_workers(tmp_path, clock, clock)
    thread = _run_a_until_evaluating(a, evaluate)
    try:
        b.start()  # công tắc tắt: B chỉ khởi động, không chạy lượt nào
        state_after_b_start = store.get("1")["state"]
    finally:
        b.stop()
        evaluate.release.set()
        thread.join(5)

    assert state_after_b_start == "running"
    assert evaluate.calls == ["1"]


def test_worker_takes_over_from_one_stuck_far_longer_than_a_cycle(tmp_path):
    # Chặn sửa quá tay: lease/khoá không được làm request kẹt mãi khi worker kia treo/chết.
    clock_a, clock_b = Clock(), Clock()
    store, evaluate, a, b = _two_workers(tmp_path, clock_a, clock_b)
    thread = _run_a_until_evaluating(a, evaluate)
    try:
        clock_b.now = NOW + timedelta(hours=6)  # A không có dấu hiệu sống suốt 6 giờ
        b.run_cycle()
        state_after_takeover = store.get("1")["state"]
    finally:
        evaluate.release.set()
        thread.join(5)

    assert evaluate.calls == ["1", "1"]
    assert state_after_takeover == "evaluated"


# -- Lỗi cấu hình không được thành 500 âm thầm (phản biện B7) ------------------------------
# AutoReviewConfig kiểm giới hạn trong get_auto_reviewer: cấu hình sai (vd. interval 5s) làm
# mọi endpoint dùng reviewer trả 500, start_auto_review chỉ ghi log, /capabilities vẫn báo
# auto review dùng được. Hợp đồng: 503 nói rõ biến sai; capabilities báo không dùng được;
# phần còn lại của API (duyệt tay) vẫn chạy.


@pytest.fixture
def misconfigured(tmp_path, monkeypatch):
    settings = Settings(
        "https://pvwa", "u", "p", "https://its", "t", ZoneInfo("Asia/Ho_Chi_Minh"),
        240, frozenset(), frozenset(), str(tmp_path / "audit.jsonl"), KEY,
        auto_review_db_path=str(tmp_path / "auto.db"),
        ai_review_feedback_path=str(tmp_path / "feedback.db"),
        auto_review_interval_seconds=5,  # dưới giới hạn 10
    )
    svc = FakeService()
    store = AutoReviewStore(settings.auto_review_db_path)
    monkeypatch.delattr(app.state, "auto_reviewer", raising=False)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_service] = lambda: svc
    app.dependency_overrides[get_auto_review_store] = lambda: store
    c = TestClient(app, raise_server_exceptions=False)
    c.settings, c.store = settings, store
    yield c
    reviewer = getattr(app.state, "auto_reviewer", None)
    if reviewer is not None:
        reviewer.stop()
    monkeypatch.delattr(app.state, "auto_reviewer", raising=False)
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/auto-review/status", None),
        ("put", "/auto-review/enabled", {"enabled": True}),
        ("post", "/auto-review/run", None),
        ("post", "/auto-review/items/7/requeue", None),
    ],
)
def test_misconfigured_auto_review_answers_503_naming_the_setting(misconfigured, method, path, body):
    kwargs = {"headers": HEADERS, **({"json": body} if body is not None else {})}
    response = getattr(misconfigured, method)(path, **kwargs)

    assert response.status_code == 503
    assert "interval_seconds" in response.json()["detail"]


def test_capabilities_report_misconfigured_auto_review_as_unavailable(misconfigured):
    response = misconfigured.get("/capabilities", headers=HEADERS)

    assert response.status_code == 200
    assert response.json()["auto_review_enabled"] is False


def test_misconfigured_auto_review_keeps_the_queue_readable(misconfigured):
    # Chặn sửa quá tay: đọc hàng đợi/ý kiến chỉ cần store, không cần cấu hình worker hợp lệ.
    assert misconfigured.get("/auto-review/items", headers=HEADERS).status_code == 200
    assert misconfigured.get("/requests/7/comments", headers=HEADERS).status_code == 200


# -- Phân quyền/vết thao tác (phản biện B6) ---------------------------------------------
# Bật auto review làm tăng tải LLM/ITSupport/PVWA, nhưng việc bật/tắt chỉ nằm trong
# control_events của SQLite, không vào audit log chính. Ý kiến nhận request_id bất kỳ, không
# giới hạn số lượng, nên DB có thể bị làm phình. Hợp đồng: bật/tắt ghi vào audit JSONL; ý kiến
# chỉ cho request có trong hàng đợi hoặc đọc được trên CyberArk; tối đa 50 ý kiến/request.


def _audit_entries(client) -> list[dict]:
    import json
    from pathlib import Path

    path = Path(client.settings.audit_log_path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_toggle_is_written_to_the_audit_log(client):
    assert client.put("/auto-review/enabled", json={"enabled": True}, headers=HEADERS).status_code == 200
    assert client.put("/auto-review/enabled", json={"enabled": False}, headers=HEADERS).status_code == 200

    toggles = [e for e in _audit_entries(client) if e.get("event") == "auto_review_toggle"]
    assert [(e["enabled"], e["actor"], e["actor_verified"]) for e in toggles] == [
        (True, "unverified:alice", False),
        (False, "unverified:alice", False),
    ]


def test_decisions_page_lists_only_decisions_after_a_toggle(client):
    # Chặn sửa quá tay: trang "Lịch sử quyết định" của ITSM coi mọi dòng là quyết định
    # (outcome/checks bắt buộc); một dòng bật/tắt làm parser ném lỗi cho cả trang.
    from app.audit import AuditLog

    AuditLog(client.settings.audit_log_path).record(decision_for(req("7")), "unverified:bob", False)
    client.put("/auto-review/enabled", json={"enabled": True}, headers=HEADERS)

    page = client.get("/decisions", headers=HEADERS).json()
    assert page["total"] == 1
    assert [e["request_id"] for e in page["items"]] == ["7"]
    assert all("outcome" in e and "checks" in e for e in page["items"])


def test_comment_on_unknown_request_is_404(client):
    r = client.post("/requests/999/comments", json={"comment": "spam"}, headers=HEADERS)

    assert r.status_code == 404
    assert client.store.comments("999", 10, 0)[1] == 0


def test_comment_on_request_known_to_cyberark_but_not_queued_is_accepted(client):
    # Chặn sửa quá tay: auto review tắt thì hàng đợi trống, ý kiến vẫn phải dùng được.
    r = client.post("/requests/8/comments", json={"comment": "đã gọi owner"}, headers=HEADERS)

    assert r.status_code == 201


def test_comments_per_request_are_capped(client):
    for n in range(50):
        client.store.add_comment("7", f"ý kiến {n}", "unverified:alice", NOW)

    r = client.post("/requests/7/comments", json={"comment": "thêm một"}, headers=HEADERS)

    assert r.status_code == 409
    assert client.store.comments("7", 1, 0)[1] == 50


# -- Dọn dữ liệu cũ (phản biện B8) -------------------------------------------------------
# Bản ghi closed và ý kiến không bao giờ bị xoá. Hợp đồng: request closed quá thời hạn lưu
# (mặc định 30 ngày) bị xoá cùng ý kiến của nó; request còn mở (kể cả ý kiến cũ) giữ nguyên.
# Lịch sử quyết định vẫn nằm trong audit JSONL, không bị ảnh hưởng.


def test_closed_request_and_its_comments_are_purged_after_retention(parts):
    store, cyberark, _, clock, reviewer = parts
    reviewer.run_cycle()
    store.add_comment("1", "owner xác nhận", "unverified:alice", clock.now)
    cyberark.pending = []
    reviewer.run_cycle()  # closed lúc NOW
    assert store.get("1")["state"] == "closed"

    clock.now = NOW + timedelta(days=31)
    reviewer.run_cycle()

    with pytest.raises(KeyError):
        store.get("1")
    assert store.comments("1", 10, 0)[1] == 0


def test_recently_closed_request_is_kept(parts):
    # Chặn sửa quá tay: chỉ xoá khi đã quá thời hạn lưu.
    store, cyberark, _, clock, reviewer = parts
    reviewer.run_cycle()
    cyberark.pending = []
    reviewer.run_cycle()

    clock.now = NOW + timedelta(days=1)
    reviewer.run_cycle()

    assert store.get("1")["state"] == "closed"


def test_open_request_keeps_old_comments(parts):
    # Chặn sửa quá tay: request còn pending thì giữ mọi ý kiến, dù cũ.
    store, _, _, clock, reviewer = parts
    reviewer.run_cycle()
    store.add_comment("1", "ghi chú cũ", "unverified:alice", clock.now)

    clock.now = NOW + timedelta(days=40)
    reviewer.run_cycle()

    assert store.get("1")["state"] == "evaluated"
    assert store.comments("1", 10, 0)[1] == 1


# -- Ngữ nghĩa cấu hình và số liệu (phản biện B9) -----------------------------------------


# AUTO_REVIEW_DEFAULT_ENABLED bị bỏ qua vĩnh viễn sau lần bật/tắt đầu tiên: ops đổi biến môi
# trường mà không có tác dụng, cũng không có dấu hiệu nào giải thích. Hợp đồng: status cho biết
# công tắc lấy từ đâu; khởi động khi giá trị đã lưu khác biến môi trường thì ghi cảnh báo.


def test_status_says_the_switch_comes_from_the_default_until_flipped(parts):
    _, _, _, _, reviewer = parts
    assert reviewer.status().get("enabled_source") == "default"

    reviewer.set_enabled(True, "unverified:alice")

    assert reviewer.status().get("enabled_source") == "switch"


def test_start_warns_when_saved_switch_overrides_the_env_default(parts, caplog):
    store, cyberark, evaluate, clock, reviewer = parts
    reviewer.set_enabled(False, "unverified:alice")
    restarted = AutoReviewer(
        cyberark.list_pending, evaluate, store, AutoReviewConfig(interval_seconds=3600),
        default_enabled=True, clock=clock,
    )

    with caplog.at_level("WARNING", logger="app.auto_review"):
        restarted.start()
        restarted.stop()

    assert "AUTO_REVIEW_DEFAULT_ENABLED" in caplog.text
    assert "unverified:alice" in caplog.text


def test_start_does_not_warn_when_saved_switch_matches_the_default(parts, caplog):
    # Chặn sửa quá tay: không cảnh báo khi không có gì mâu thuẫn.
    store, cyberark, evaluate, clock, reviewer = parts
    reviewer.set_enabled(False, "unverified:alice")
    restarted = AutoReviewer(
        cyberark.list_pending, evaluate, store, AutoReviewConfig(interval_seconds=3600),
        default_enabled=False, clock=clock,
    )

    with caplog.at_level("WARNING", logger="app.auto_review"):
        restarted.start()
        restarted.stop()

    assert "AUTO_REVIEW_DEFAULT_ENABLED" not in caplog.text


# capabilities.auto_review_enabled nghĩa là "dùng được" (store + cấu hình), không phải "công
# tắc đang bật". ITSM dựa vào nó để hiện tab (phải hiện cả khi tắt, để bật lại được), nên
# không đổi nghĩa. Hợp đồng: thêm auto_review_available rõ nghĩa, giữ tên cũ cho tới khi ITSM
# chuyển sang.


def test_capabilities_name_availability_explicitly(client):
    body = client.get("/capabilities", headers=HEADERS).json()

    assert body.get("auto_review_available") is True
    assert body["auto_review_enabled"] is True  # tên cũ, ITSM còn dùng


def test_capabilities_availability_does_not_follow_the_switch(client):
    # Chặn sửa quá tay: tắt công tắc không được làm tab biến mất.
    client.put("/auto-review/enabled", json={"enabled": False}, headers=HEADERS)

    body = client.get("/capabilities", headers=HEADERS).json()

    assert body["auto_review_enabled"] is True
    assert body.get("auto_review_available", True) is True


# stats.evaluated đếm cả kết quả save_result đã bỏ (request bị worker khác tiếp quản hoặc
# đổi trạng thái trong lúc đánh giá), nên last_cycle báo "đã đánh giá" nhiều hơn số kết quả
# thật sự được lưu. Hợp đồng: kết quả bị bỏ đếm riêng ở ``discarded``.


def test_discarded_result_is_not_counted_as_evaluated(parts):
    store, _, _, clock, reviewer = parts

    def evaluate_while_taken_over(r):
        store.release_running(clock.now)  # vd. worker khác tiếp quản: request không còn running
        return decision_for(r)

    reviewer._evaluate = evaluate_while_taken_over

    stats = reviewer.run_cycle()

    assert store.get("1")["state"] == "queued"  # kết quả không được lưu
    assert stats.evaluated == 0
    assert asdict(stats).get("discarded") == 1
    assert reviewer.status()["last_cycle"].get("discarded") == 1
