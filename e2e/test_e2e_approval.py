"""Browser -> ITSM frontend -> BFF -> CyberArk Agent -> fakes, one scenario per test.

Each test compares three things: what the screen says, the Confirm calls the fake PVWA
counted, and the agent's audit log. Only fake systems and test accounts are used.
"""
from __future__ import annotations

import re
import time

from playwright.sync_api import expect

APPROVE_ID = "req-approve-001"


def row(page, request_id: str):
    return page.locator(f"table.access-table tbody tr:has(> td:first-child > code:text-is('{request_id}'))")


def events(stack, request_id: str) -> list[str]:
    return [line.get("event") for line in stack.audit() if line["request_id"] == request_id]


def dry_run(page, request_id: str, badge: str):
    row(page, request_id).get_by_role("button", name="Đánh giá thử").click()
    expect(row(page, request_id).locator(".access-outcome .pill")).to_have_text(badge)


def approve(page, request_id: str, *, double: bool = False):
    row(page, request_id).get_by_role("button", name="Duyệt thật").click()
    dialog = page.get_by_role("alertdialog")
    expect(dialog).to_contain_text(request_id)
    confirm = dialog.get_by_role("button", name="Duyệt thật trên CyberArk")
    if double:
        confirm.dblclick()
    else:
        confirm.click()
    expect(dialog).to_be_hidden(timeout=20_000)


def wait_for(check, seconds: float = 20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.2)
    raise AssertionError("condition not met in time")


# 1, 12 -----------------------------------------------------------------------------------


def test_valid_request_is_reviewed_read_only_then_approved_exactly_once(stack, login):
    op = login("e2e_operator")
    page = op.open("access-approval")
    expect(row(page, APPROVE_ID)).to_be_visible()
    assert op.calls(r"/api/security/requests/") == []  # opening the list reviews nothing

    row(page, APPROVE_ID).get_by_role("button", name="Chi tiết").click()
    expect(page.get_by_text("Đã lấy được CR")).to_be_visible()
    # Reviewers' notes are read too when auto review is on (a GET, nothing evaluated or decided).
    assert [c for c in op.calls(r"/api/security/requests/") if not c[1].endswith("/comments")] == [
        ("GET", f"http://127.0.0.1:14173/api/security/requests/{APPROVE_ID}/review")
    ]
    assert {m for m, _ in op.calls(r"/api/security/requests/.*/comments$")} <= {"GET"}
    assert stack.audit() == []  # the review wrote nothing

    dry_run(page, APPROVE_ID, "Đạt điều kiện (chưa duyệt)")
    assert stack.confirms()[APPROVE_ID] == 0  # a dry run never confirms
    assert events(stack, APPROVE_ID) == ["decision"]

    approve(page, APPROVE_ID, double=True)
    expect(page.get_by_text(f"Đã duyệt yêu cầu {APPROVE_ID} trên CyberArk.")).to_be_visible()
    assert stack.confirms()[APPROVE_ID] == 1
    assert events(stack, APPROVE_ID) == ["decision", "human_approval_started", "human_approval_applied"]
    assert len(op.calls(r"/human-decision$")) == 1
    expect(row(page, APPROVE_ID)).to_have_count(0)

    page.get_by_role("tab", name=re.compile("Lịch sử duyệt")).click()
    history = page.locator("tbody tr", has_text=APPROVE_ID)
    expect(history.filter(has_text="Đã duyệt trên CyberArk")).to_have_count(1)
    expect(history.filter(has_text="Bắt đầu gọi Confirm")).to_have_count(1)
    expect(history.filter(has_text="e2e_operator")).to_have_count(3)


# 2, 3 ------------------------------------------------------------------------------------


def test_ineligible_requests_and_bad_change_requests_go_to_a_person(stack, login):
    stack.sim("PUT", "itsupport:/sim/changes/654321", json={
        "status": {"name": "Planning"}, "approval_status": {"name": "Pending"},
        "scheduled_start_time": {"value": str(int(time.time() * 1000))},
        "scheduled_end_time": {"value": str(int((time.time() + 4 * 3600) * 1000))},
    })
    stack.sim("POST", "/sim/e2e/seed", json={"requests": [{
        "request_id": "req-cr-bad", "requester": "frank",
        "reason": "Thực hiện golive theo change CHG-654321 để xử lý lỗi timeout trên nginx",
    }]})
    page = login("e2e_operator").open("access-approval")
    for request_id in ("req-vague-001", "req-excluded-001", "req-cr-bad"):
        dry_run(page, request_id, "Chuyển người có thẩm quyền")
        expect(row(page, request_id).get_by_role("button", name="Duyệt thật")).to_be_disabled()
    detail = page.locator(".access-detail-row", has_text="CHG-654321")
    expect(detail.locator(".check-fail")).not_to_have_count(0)
    dry_run(page, APPROVE_ID, "Đạt điều kiện (chưa duyệt)")
    assert sum(stack.confirms().values()) == 0


# 4, 5 ------------------------------------------------------------------------------------


def test_changed_snapshot_and_requests_handled_elsewhere_are_never_approved(stack, login):
    page = login("e2e_operator").open("access-approval")
    dry_run(page, APPROVE_ID, "Đạt điều kiện (chưa duyệt)")
    stack.sim("POST", f"/sim/e2e/requests/{APPROVE_ID}", json={
        "reason": "Thực hiện golive theo change CHG-123456 để xử lý lỗi timeout trên nginx và DB",
    })
    approve(page, APPROVE_ID)
    expect(page.get_by_text(re.compile(f"{APPROVE_ID}: Snapshot đã đổi"))).to_be_visible()

    dry_run(page, "req-no-cr-001", "Đạt điều kiện (chưa duyệt)")
    stack.sim("POST", "/sim/e2e/requests/req-no-cr-001", json={"status": "Confirmed"})
    approve(page, "req-no-cr-001")
    expect(page.locator(".banner", has_text="req-no-cr-001").first).to_be_visible()
    expect(page.get_by_text(re.compile("Đã duyệt yêu cầu req-no-cr-001"))).to_have_count(0)
    assert stack.confirms() == {k: 0 for k in stack.confirms()}
    assert "human_approval_started" not in events(stack, APPROVE_ID)


# 6, 13 -----------------------------------------------------------------------------------


def test_bff_timeout_on_confirm_is_held_across_reload_then_reconciled_without_retry(stack, login):
    stack.sim("POST", "/sim/e2e/confirm-delay", json={"seconds": 8})  # BFF gives up after 5 s
    op = login("e2e_operator")
    page = op.open("access-approval")
    dry_run(page, APPROVE_ID, "Đạt điều kiện (chưa duyệt)")
    approve(page, APPROVE_ID)
    expect(page.get_by_text(re.compile("chưa xác định được đã duyệt hay chưa"))).to_be_visible()
    reconcile = page.get_by_role("button", name=f"Đối soát {APPROVE_ID}")
    expect(reconcile).to_be_visible()

    page.reload()  # and a tab switch: the hold survives both
    page.get_by_role("tab", name=re.compile("Lịch sử duyệt")).click()
    page.get_by_role("tab", name=re.compile("Duyệt truy cập đặc quyền")).click()
    expect(reconcile).to_be_visible()

    wait_for(lambda: stack.confirms()[APPROVE_ID] == 1)  # the agent finished meanwhile
    reconcile.click()
    expect(page.get_by_text(re.compile("Không có thao tác duyệt nào đang treo"))).to_be_visible()
    expect(reconcile).to_have_count(0)
    assert stack.confirms()[APPROVE_ID] == 1
    assert len(op.calls(r"/human-decision$")) == 1
    assert events(stack, APPROVE_ID)[-2:] == ["human_approval_started", "human_approval_applied"]


def test_http_200_uncertain_confirm_stays_held_until_cyberark_tells(stack, login):
    stack.sim("POST", "/sim/faults", json={"operation": "confirm", "mode": "http_500"})
    page = login("e2e_operator").open("access-approval")
    dry_run(page, APPROVE_ID, "Đạt điều kiện (chưa duyệt)")
    approve(page, APPROVE_ID)
    expect(page.get_by_text(re.compile("chưa xác định được đã duyệt hay chưa"))).to_be_visible()
    reconcile = page.get_by_role("button", name=f"Đối soát {APPROVE_ID}")

    reconcile.click()  # CyberArk still says Pending: nobody knows yet
    expect(page.get_by_text(re.compile("Đối soát chưa xác nhận kết quả"))).to_be_visible()
    expect(reconcile).to_be_visible()

    stack.sim("POST", f"/sim/e2e/requests/{APPROVE_ID}", json={"status": "Confirmed"})
    reconcile.click()
    expect(page.get_by_text(f"Đã duyệt yêu cầu {APPROVE_ID} trên CyberArk.")).to_be_visible()
    expect(reconcile).to_have_count(0)
    assert stack.confirms()[APPROVE_ID] == 0  # the fake failed it; no second Confirm was sent
    assert events(stack, APPROVE_ID)[-1] == "human_approval_reconciled_confirmed"


def test_lost_connection_is_unknown_and_reconciliation_releases_it(stack, login):
    op = login("e2e_operator")
    page = op.open("access-approval")
    dry_run(page, APPROVE_ID, "Đạt điều kiện (chưa duyệt)")
    row(page, APPROVE_ID).get_by_role("button", name="Duyệt thật").click()
    op.context.set_offline(True)
    page.get_by_role("alertdialog").get_by_role("button", name="Duyệt thật trên CyberArk").click()
    expect(page.get_by_text(re.compile("chưa xác định được đã duyệt hay chưa"))).to_be_visible()
    op.context.set_offline(False)
    page.get_by_role("button", name=f"Đối soát {APPROVE_ID}").click()
    expect(page.get_by_text(re.compile("Không có thao tác duyệt nào đang treo"))).to_be_visible()
    assert stack.confirms()[APPROVE_ID] == 0


# 7 ---------------------------------------------------------------------------------------


def test_two_operators_at_once_produce_one_confirm(stack, login):
    stack.sim("POST", "/sim/e2e/confirm-delay", json={"seconds": 1})
    pages = [login(name).open("access-approval") for name in ("e2e_operator", "e2e_operator2")]
    for page in pages:
        dry_run(page, APPROVE_ID, "Đạt điều kiện (chưa duyệt)")
        row(page, APPROVE_ID).get_by_role("button", name="Duyệt thật").click()
    for page in pages:
        page.get_by_role("alertdialog").get_by_role("button", name="Duyệt thật trên CyberArk").click()
    for page in pages:
        expect(page.get_by_role("alertdialog")).to_be_hidden(timeout=20_000)
    wins = sum(page.get_by_text(f"Đã duyệt yêu cầu {APPROVE_ID} trên CyberArk.").count() for page in pages)
    assert wins == 1
    assert stack.confirms()[APPROVE_ID] == 1
    assert events(stack, APPROVE_ID).count("human_approval_applied") == 1


# 8 ---------------------------------------------------------------------------------------


def reject(page, request_id: str, reason: str):
    row(page, request_id).get_by_role("button", name="Chi tiết").click()
    page.get_by_role("button", name="Từ chối trên CyberArk").click()
    dialog = page.get_by_role("alertdialog")
    submit = dialog.get_by_role("button", name="Từ chối trên CyberArk")
    expect(submit).to_be_disabled()
    dialog.get_by_role("textbox").fill(reason)
    submit.click()
    expect(dialog).to_be_hidden(timeout=20_000)


def test_rejection_needs_a_reason_and_is_sent_to_cyberark_once(stack, login):
    page = login("e2e_operator").open("access-approval")
    reject(page, APPROVE_ID, "Sai cửa sổ bảo trì")
    expect(page.get_by_text(f"Đã từ chối yêu cầu {APPROVE_ID} trên CyberArk.")).to_be_visible()
    state = stack.sim_state()["requests"][APPROVE_ID]
    assert (state["status"], state["reject_count"], state["confirm_count"]) == ("Rejected", 1, 0)
    assert "Sai cửa sổ bảo trì" in state["last_reject_reason"]
    assert events(stack, APPROVE_ID)[-2:] == ["human_rejection_started", "human_rejection_applied"]
    expect(row(page, APPROVE_ID)).to_have_count(0)  # CyberArk no longer lists it


def test_failed_reject_is_held_and_reconciled_without_a_second_reject(stack, login):
    stack.sim("POST", "/sim/faults", json={"operation": "reject", "mode": "http_500"})
    page = login("e2e_operator").open("access-approval")
    reject(page, APPROVE_ID, "Không có CR")
    expect(page.get_by_text(re.compile("chưa xác định được đã từ chối hay chưa"))).to_be_visible()
    reconcile = page.get_by_role("button", name=f"Đối soát {APPROVE_ID}")
    expect(reconcile).to_be_visible()
    held = row(page, APPROVE_ID)  # nothing else may be started on it meanwhile
    expect(held.get_by_role("button", name="Đang xử lý…")).to_be_disabled()
    expect(held.get_by_role("button", name="Duyệt thật")).to_be_disabled()

    reconcile.click()  # CyberArk still says Pending
    expect(page.get_by_text(re.compile("Đối soát chưa xác nhận kết quả"))).to_be_visible()
    stack.sim("POST", f"/sim/e2e/requests/{APPROVE_ID}", json={"status": "Rejected"})
    reconcile.click()
    expect(page.get_by_text(f"Đã từ chối yêu cầu {APPROVE_ID} trên CyberArk.")).to_be_visible()
    expect(reconcile).to_have_count(0)
    state = stack.sim_state()["requests"][APPROVE_ID]
    assert (state["reject_count"], state["confirm_count"]) == (0, 0)  # the fake failed the only call
    assert events(stack, APPROVE_ID)[-1] == "human_rejection_reconciled_confirmed"


def test_ai_review_feedback_is_stored_once_through_the_bff(stack, login):
    # The AI gateway is only reachable on the corporate network, so the form itself (shown only
    # under a completed AI Review) is covered by unit tests; this checks the stored path end to end.
    op = login("e2e_operator")
    fp = op.api("GET", f"/api/security/requests/{APPROVE_ID}/review").json()["snapshot_fingerprint"]
    body = {"snapshot_fingerprint": fp, "ai_verdict": "uncertain", "feedback": "incorrect", "comment": "CR sai"}
    path = f"/api/security/requests/{APPROVE_ID}/ai-review-feedback"
    assert op.api("POST", path, data={**body, "comment": ""}).status == 422
    first = op.api("POST", path, data=body)
    assert first.status == 201, first.text()
    assert first.json()["actor"] == "unverified:e2e_operator"
    assert op.api("POST", path, data=body).status == 409
    assert login("e2e_viewer").api("POST", path, data=body).status == 403
    page = login("e2e_viewer").api("GET", f"/api/security/ai-review-feedback?request_id={APPROVE_ID}").json()
    assert page["total"] == 1 and page["items"][0]["comment"] == "CR sai"
    assert stack.confirms()[APPROVE_ID] == 0
    assert stack.sim_state()["requests"][APPROVE_ID]["reject_count"] == 0
    caps = op.api("GET", "/api/security/capabilities").json()
    assert caps["reject_enabled"] is True and caps["ai_review_feedback_enabled"] is True


# 9 ---------------------------------------------------------------------------------------


def test_batch_is_a_dry_run_only_even_for_admin(stack, login):
    admin = login("e2e_admin")
    page = admin.open("access-approval")
    page.get_by_role("button", name="Đánh giá thử tất cả").click()
    expect(page.get_by_text(re.compile(r"Đánh giá thử 4 yêu cầu: 2 đạt điều kiện, 2 chuyển"))).to_be_visible()
    expect(page.get_by_role("button", name="Duyệt thật tất cả")).to_have_count(0)
    assert admin.api("POST", "/api/security/process-pending/approve").status in (404, 405)
    assert sum(stack.confirms().values()) == 0


# 10 --------------------------------------------------------------------------------------


def test_rights_are_enforced_by_the_bff_not_only_hidden(stack, login):
    viewer = login("e2e_viewer")
    page = viewer.open("access-approval")
    expect(row(page, APPROVE_ID).get_by_role("button", name="Đánh giá thử")).to_be_disabled()
    expect(page.get_by_role("button", name="Duyệt thật tất cả")).to_have_count(0)
    assert viewer.api("POST", f"/api/security/requests/{APPROVE_ID}/evaluate").status == 403
    body = {"action": "APPROVE", "snapshot_fingerprint": "a" * 64, "comment": ""}
    assert viewer.api("POST", f"/api/security/requests/{APPROVE_ID}/human-decision", data=body).status == 403

    operator = login("e2e_operator")
    operator.open("access-approval")
    expect(operator.page.get_by_role("button", name="Duyệt thật tất cả")).to_have_count(0)
    record = {"reason_text": "Khởi động lại dịch vụ nginx", "category": "incident", "guidance": ""}
    assert operator.api("POST", "/api/security/reason-knowledge", data=record).status == 403

    outsider = login("e2e_noscope")
    assert outsider.api("GET", "/api/security/pending").status == 403
    outsider.open("access-approval")
    expect(outsider.page.get_by_role("tab", name=re.compile("Duyệt truy cập đặc quyền"))).to_have_count(0)
    assert sum(stack.confirms().values()) == 0


# 11 --------------------------------------------------------------------------------------


def test_reason_knowledge_crud_classification_and_feedback(stack, login):
    admin = login("e2e_admin")
    page = admin.open("reason-knowledge")
    expect(page.get_by_role("heading", name="Mẫu lý do", exact=True)).to_be_visible()
    page.get_by_label("Nội dung mẫu").fill("Khởi động lại dịch vụ nginx theo CR đã duyệt")
    page.get_by_label("Nhóm lý do").fill("incident")
    page.get_by_role("button", name="Lưu mẫu").click()
    expect(page.get_by_text("Đã lưu mẫu.")).to_be_visible()

    page.get_by_label("Tìm lý do").fill("nginx")
    item = page.locator("li", has_text="Khởi động lại dịch vụ nginx")
    expect(item).to_have_count(1)
    item.get_by_role("button", name="Sửa mẫu").click()
    page.get_by_label("Hướng dẫn").fill("Cần mã CR hợp lệ")
    page.get_by_role("button", name="Lưu mẫu").click()
    expect(page.get_by_text("Cần mã CR hợp lệ")).to_be_visible()

    page.get_by_label("Lý do cần phân loại").fill("Khởi động lại nginx")
    page.get_by_role("button", name="Phân loại").click()
    expect(page.get_by_text(re.compile("Đã tắt phân loại"))).to_be_visible()  # AI off in E2E

    feedback = {"reason_text": "Khởi động lại nginx", "feedback": "incorrect"}
    assert admin.api("POST", "/api/security/reason-knowledge/feedback", data=feedback).status == 422
    feedback.update(comment="Sai nhóm", actual_category=None)
    assert admin.api("POST", "/api/security/reason-knowledge/feedback", data=feedback).status == 201

    item.get_by_role("button", name="Tắt mẫu").click()
    item.get_by_role("button", name="Xác nhận tắt").click()
    expect(page.get_by_text("Đã tắt mẫu.")).to_be_visible()
    expect(page.locator("li", has_text="Khởi động lại dịch vụ nginx")).to_have_count(0)

    page.reload()
    expect(page.locator("li", has_text="Sai nhóm")).to_have_count(1)  # feedback history


# 14 --------------------------------------------------------------------------------------


def test_keyboard_only_confirmation_on_a_narrow_screen(stack, login):
    page = login("e2e_operator", viewport={"width": 360, "height": 740}).open("access-approval")
    dry_run(page, APPROVE_ID, "Đạt điều kiện (chưa duyệt)")
    button = row(page, APPROVE_ID).get_by_role("button", name="Duyệt thật")
    button.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("alertdialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Huỷ")).to_be_focused()
    box = dialog.bounding_box()
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= 360
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(button).to_be_focused()
    assert stack.confirms()[APPROVE_ID] == 0


def test_layout_has_no_page_level_horizontal_scroll(stack, login):
    for width in (360, 768, 1366, 1920):
        page = login("e2e_admin", viewport={"width": width, "height": 900}).open("access-approval")
        expect(row(page, APPROVE_ID)).to_be_visible()
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 1, f"{width}px: page scrolls sideways by {overflow}px"


# 15 --------------------------------------------------------------------------------------


def test_auto_review_in_the_approval_table_never_approves(stack, login):
    admin = login("e2e_admin")
    page = admin.open("access-approval")
    switch = page.get_by_role("switch", name="Tự động quét và đánh giá")
    try:
        switch.click()
        expect(page.get_by_text("Đã bật tự động quét và đánh giá.")).to_be_visible()
        expect(switch).to_have_attribute("aria-checked", "true")
        page.get_by_role("button", name="Chạy ngay").click()
        # The result lands in its own column of the same table, within a poll or two.
        expect(row(page, APPROVE_ID).get_by_text("Chính sách: đạt")).to_be_visible(timeout=30_000)
        expect(row(page, APPROVE_ID).get_by_text("Bấm “Đánh giá thử” để duyệt")).to_be_visible()
        expect(row(page, APPROVE_ID).get_by_role("button", name="Duyệt thật")).to_be_disabled()
        # The person's own dry run still drives "Duyệt thật"; the selector reads only that cell.
        dry_run(page, APPROVE_ID, "Đạt điều kiện (chưa duyệt)")
        expect(row(page, APPROVE_ID).get_by_role("button", name="Duyệt thật")).to_be_enabled()
        assert stack.confirms()[APPROVE_ID] == 0
        assert not any(e.get("applied") for e in stack.audit() if e.get("request_id") == APPROVE_ID)
    finally:
        # Later scenarios count audit events: no scheduled cycle may run behind them.
        assert admin.api("PUT", "/api/security/auto-review/enabled", data={"enabled": False}).status == 200
