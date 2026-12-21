"""Bước 2: nhận diện lý do chung chung (không nói rõ lỗi gì / thao tác nào cần Root)."""
import re

from app.models import CheckResult

NAME = "reason"

# Mã CR: "change 123456", "CR123456", "CH-11046", "CHG-123456"
# ITSupport/CyberArk thực tế có thể dùng tiền tố CH (không chỉ CR/CHG).
CR_PATTERN = re.compile(r"(?:\bchange|\bcr|\bch|\bchg)[\s#:_-]*(\d{4,})", re.IGNORECASE)

# Thao tác cần quyền root. Các từ viết tắt mơ hồ như "config" không được chấp nhận.
ACTION_WORDS = (
    "restart", "reboot", "install", "upgrade", "patch", "deploy", "golive", "go-live", "go live",
    "rollback", "mount", "chmod", "chown", "systemctl", "kill", "edit", "sửa",
    "cài", "nâng cấp", "cập nhật", "triển khai", "khởi động lại", "cấu hình",
    "xóa", "dọn", "backup", "restore", "thay đổi cấu hình", "thay doi cau hinh",
)
# Đối tượng hoặc nguyên nhân phải được nêu cụ thể; không chấp nhận lý do chung chung.
TARGET_WORDS = (
    "error", "lỗi", "fail", "timeout", "disk", "full", "log", "port", "cpu", "memory", "oom",
    "service", "database", "nginx", "tomcat", "jboss", "oracle", "kernel", "cert",
    "incident", "ticket", "t24", "cơ sở dữ liệu", "co so du lieu",
)
# Chỉ từ viết tắt mơ hồ bị từ chối. Các thuật ngữ vận hành quen thuộc như DB
# và mã hệ thống/sản phẩm như T24 đủ rõ để người duyệt hiểu.
# Environment/service labels are common operational vocabulary, not by themselves
# evidence of a vague reason. Reject only shorthand that obscures the operation.
ABBREVIATIONS = {"cfg", "config", "env"}
MIN_WORDS = 5


def _contains_term(text: str, term: str) -> bool:
    """Match a word or phrase without accepting it inside another word."""
    pattern = rf"(?<!\w){re.escape(term)}(?!\w)"
    return re.search(pattern, text, flags=re.UNICODE) is not None


def extract_cr_id(reason: str) -> str | None:
    m = CR_PATTERN.search(reason)
    return m.group(1) if m else None


def check_reason(reason: str) -> CheckResult:
    text = reason.strip().lower()
    if len(text.split()) < MIN_WORDS:
        return CheckResult(
            NAME, False,
            "lý do quá ngắn/chung chung, chưa nêu rõ lỗi và thao tác cần Root",
            source="cyberark", code="REASON_TOO_VAGUE",
        )
    words = set(re.findall(r"[\w-]+", text, flags=re.UNICODE))
    disallowed_abbreviations = words & ABBREVIATIONS
    if disallowed_abbreviations:
        return CheckResult(
            NAME,
            False,
            "lý do chứa từ viết tắt; cần ghi đầy đủ nội dung và mục đích truy cập",
            source="cyberark",
            code="REASON_ABBREVIATED",
            evidence={"abbreviations": sorted(disallowed_abbreviations)},
        )
    has_cr = extract_cr_id(text) is not None
    has_action = any(_contains_term(text, word) for word in ACTION_WORDS)
    has_target = any(_contains_term(text, word) for word in TARGET_WORDS)
    if not (has_action and has_target):
        missing = "thao tác cần Root" if not has_action else "lỗi/đối tượng cụ thể"
        if has_cr:
            return CheckResult(
                NAME, False, f"lý do có CR nhưng vẫn thiếu {missing}",
                source="cyberark", code="REASON_INCOMPLETE",
            )
        return CheckResult(
            NAME, False, f"lý do chung chung, thiếu {missing}",
            source="cyberark", code="REASON_INCOMPLETE",
        )
    if has_cr:
        return CheckResult(
            NAME, True, "lý do nêu rõ thao tác, đối tượng và có tham chiếu CR",
            source="cyberark", code="REASON_SPECIFIC",
        )
    return CheckResult(
        NAME, True, "lý do nêu rõ lỗi và thao tác",
        source="cyberark", code="REASON_SPECIFIC",
    )
