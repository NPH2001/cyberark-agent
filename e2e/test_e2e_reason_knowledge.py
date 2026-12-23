"""Tab "Dữ liệu lý do AI" end to end: Browser -> ITSM frontend -> BFF -> agent (scripted classifier).

The classifier is the only stand-in (``e2e/agent_app.py``); each test also checks that nothing
reached CyberArk: no Confirm on the fake PVWA and no line in the agent's approval audit.
"""
from __future__ import annotations

import re

from playwright.sync_api import expect

BASE = "/api/security/reason-knowledge"
NGINX = {"reason_text": "Khởi động lại dịch vụ nginx do timeout cổng 443", "category": "incident",
         "guidance": "Nêu rõ dịch vụ và lỗi"}
PATCH_APP = {"reason_text": "Triển khai bản vá ứng dụng theo CR đã duyệt", "category": "change",
             "guidance": ""}


def seed(session, *records) -> list[dict]:
    created = []
    for record in records:
        resp = session.api("POST", BASE, data=record)
        assert resp.status == 201, resp.text()
        created.append(resp.json())
    return created


def nothing_reached_cyberark(stack) -> None:
    assert sum(stack.confirms().values()) == 0
    assert stack.audit() == []


def tab(page):
    return page.get_by_role("tab", name=re.compile("Dữ liệu lý do AI"))


def section(page, heading: str):
    return page.locator("section.panel", has=page.get_by_role("heading", name=heading, exact=True))


def classify(page, text: str, button: str = "Phân loại"):
    page.get_by_label("Lý do cần phân loại").fill(text)
    page.get_by_role("button", name=button).click()


# 16 --------------------------------------------------------------------------------------


def test_completed_classification_and_feedback_are_sent_once_through_the_ui(stack, login):
    nginx, _ = seed(login("e2e_admin"), NGINX, PATCH_APP)
    stack.script_classifier()
    op = login("e2e_operator")
    page = op.open("reason-knowledge")

    classify(page, "Cần khởi động lại nginx vì timeout")
    review = section(page, "Phân loại thử")
    expect(review.get_by_text(re.compile(r"Đã phân loại · incident · Độ tin cậy: cao"))).to_be_visible()

    page.get_by_label("Kết quả").select_option(label="Sai")
    send = page.get_by_role("button", name="Gửi phản hồi")
    expect(send).to_be_disabled()  # "Sai" needs the real category or a comment
    page.get_by_label("Nhóm thực tế").fill("  change ")
    send.dblclick()
    expect(page.get_by_text(re.compile("Đã ghi nhận phản hồi"))).to_be_visible()
    expect(page.get_by_role("button", name="Đã gửi phản hồi")).to_be_disabled()

    history = section(page, "Lịch sử phản hồi")
    expect(history.locator("li", has_text="Dự đoán: incident · Thực tế: change")).to_have_count(1)
    expect(history.locator("li", has_text="e2e_operator")).to_have_count(1)

    rows = stack.reason_rows()
    assert len(rows) == 1
    assert (rows[0]["feedback"], rows[0]["reason_id"], rows[0]["predicted_category"],
            rows[0]["actual_category"], rows[0]["comment"]) == (
        "incorrect", nginx["id"], "incident", "change", None)
    assert rows[0]["actor"].endswith("e2e_operator")
    assert len(op.calls(r"/reason-knowledge/feedback$")) == 1

    # Same result again in the same sign-in: the screen remembers it was already sent.
    page.get_by_role("tab", name=re.compile("Duyệt truy cập đặc quyền")).click()
    tab(page).click()
    classify(page, "Cần khởi động lại nginx vì timeout")
    expect(page.get_by_role("button", name="Đã gửi phản hồi")).to_be_disabled()
    assert stack.classifier_calls() == 2
    assert len(stack.reason_rows()) == 1
    assert len(stack.reason_rows("security_reason_knowledge")) == 2  # free text was not stored
    nothing_reached_cyberark(stack)


def test_unavailable_classification_retries_three_times_then_a_new_text_starts_over(stack, login):
    seed(login("e2e_admin"), NGINX)
    stack.script_classifier("unavailable", "unavailable", "unavailable")
    page = login("e2e_operator").open("reason-knowledge")

    classify(page, "Khởi động lại nginx")
    expect(page.get_by_text(re.compile("Dịch vụ chưa sẵn sàng"))).to_be_visible()
    retry = page.get_by_role("button", name="Thử phân loại lại")
    for expected in (2, 3):
        expect(retry).to_be_enabled()
        retry.click()
        _wait_calls(stack, expected)
    expect(page.get_by_text("Đã hết lượt thử cho lần nhập này.")).to_be_visible()
    expect(retry).to_be_disabled()
    expect(page.get_by_role("button", name="Gửi phản hồi")).to_have_count(0)

    classify(page, "Khởi động lại nginx do timeout")
    expect(page.get_by_text(re.compile(r"Đã phân loại · incident"))).to_be_visible()
    assert stack.classifier_calls() == 4
    nothing_reached_cyberark(stack)


def _wait_calls(stack, count: int) -> None:
    import time

    deadline = time.monotonic() + 10
    while stack.classifier_calls() < count and time.monotonic() < deadline:
        time.sleep(0.1)
    assert stack.classifier_calls() == count


# 17 --------------------------------------------------------------------------------------


def test_a_viewer_only_reads_and_an_account_without_the_scope_never_sees_the_tab(stack, login):
    seed(login("e2e_admin"), NGINX)
    stack.script_classifier()
    viewer = login("e2e_viewer")
    page = viewer.open("reason-knowledge")
    expect(page.get_by_text(re.compile("Khởi động lại dịch vụ nginx"))).to_be_visible()
    expect(page.get_by_role("heading", name="Lịch sử phản hồi")).to_be_visible()
    expect(page.get_by_role("heading", name="Phân loại thử")).to_have_count(0)
    expect(page.get_by_label("Nội dung mẫu")).to_have_count(0)
    expect(page.get_by_role("button", name="Sửa mẫu")).to_have_count(0)
    expect(page.get_by_role("button", name="Tắt mẫu")).to_have_count(0)
    assert viewer.api("POST", BASE + "/classify", data={"reason_text": "abc"}).status == 403
    feedback = {"reason_text": "abc", "feedback": "correct"}
    assert viewer.api("POST", BASE + "/feedback", data=feedback).status == 403
    assert viewer.api("POST", BASE, data=PATCH_APP).status == 403
    assert stack.classifier_calls() == 0
    assert stack.reason_rows() == []

    outsider = login("e2e_noscope")
    page = outsider.open("reason-knowledge")
    expect(page.get_by_role("tab").first).to_be_visible()
    expect(tab(page)).to_have_count(0)
    expect(page.get_by_role("heading", name="Mẫu lý do", exact=True)).to_have_count(0)
    assert outsider.api("GET", BASE).status == 403
    nothing_reached_cyberark(stack)


# 18 --------------------------------------------------------------------------------------


LONG = {
    "reason_text": "Xử lý sự cố theo https://itsm.example.vn/requests/" + "A1b2C3d4" * 20
    + " và kiểm tra log",
    "category": "c" * 100,
    "guidance": "Tham chiếu " + "x" * 300,
}


def test_reason_tab_has_no_page_level_horizontal_scroll_with_long_text(stack, login):
    seed(login("e2e_admin"), NGINX, LONG)
    stack.script_classifier()
    for width in (360, 768, 1366, 1920):
        session = login("e2e_admin", viewport={"width": width, "height": 900})
        page = session.open("reason-knowledge")
        expect(page.get_by_text(re.compile("A1b2C3d4A1b2"))).to_be_visible()
        classify(page, LONG["reason_text"])
        expect(page.get_by_text(re.compile("Đã phân loại"))).to_be_visible()
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 1, f"{width}px: page scrolls sideways by {overflow}px"
        session.close()


# 19 --------------------------------------------------------------------------------------


def test_an_admin_can_add_and_disable_an_example_with_the_keyboard_only(stack, login):
    page = login("e2e_admin", viewport={"width": 360, "height": 740}).open("reason-knowledge")
    page.get_by_label("Nội dung mẫu").focus()
    page.keyboard.type(NGINX["reason_text"])
    page.keyboard.press("Tab")
    page.keyboard.type(NGINX["category"])
    page.keyboard.press("Tab")
    page.keyboard.type("Nêu rõ dịch vụ")
    page.keyboard.press("Tab")
    expect(page.get_by_role("button", name="Lưu mẫu")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_text("Đã lưu mẫu.")).to_be_visible()

    item = page.locator("li", has_text="Khởi động lại dịch vụ nginx")
    item.get_by_role("button", name="Tắt mẫu").focus()
    page.keyboard.press("Enter")
    confirm = item.get_by_role("button", name="Xác nhận tắt")
    expect(confirm).to_be_visible()
    confirm.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_text("Đã tắt mẫu.")).to_be_visible()
    rows = stack.reason_rows("security_reason_knowledge")
    assert [r["enabled"] for r in rows] == [0]
    nothing_reached_cyberark(stack)


FOCUSED = "() => document.activeElement && document.activeElement.tagName"


def _many(login, n: int = 12) -> None:
    seed(login("e2e_admin"), *[
        {**NGINX, "reason_text": f"Mẫu lý do số {i:02d} để kiểm tra"} for i in range(n)
    ])


def test_editing_an_example_brings_the_form_into_view(stack, login):
    _many(login)
    page = login("e2e_admin", viewport={"width": 360, "height": 740}).open("reason-knowledge")
    page.get_by_role("button", name="Sửa mẫu").first.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_label("Nội dung mẫu")).to_be_focused()
    expect(page.get_by_role("heading", name="Sửa mẫu lý do")).to_be_in_viewport()


def test_disable_confirmation_keeps_keyboard_focus(stack, login):
    _many(login, 2)
    page = login("e2e_admin").open("reason-knowledge")
    page.get_by_role("button", name="Tắt mẫu").first.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Huỷ tắt")).to_be_visible()
    assert page.evaluate(FOCUSED) == "BUTTON"
    page.get_by_role("button", name="Huỷ tắt").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Huỷ tắt")).to_have_count(0)
    assert page.evaluate(FOCUSED) == "BUTTON"
