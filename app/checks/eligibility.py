"""Bước 1: kiểm tra điều kiện request (trạng thái, thời gian, safe ngoại lệ)."""
from datetime import datetime

from app.models import AccessRequest, CheckResult

NAME = "eligibility"
MAX_REQUEST_DURATION_MINUTES = 24 * 60


def format_duration(minutes: float) -> str:
    """Format a duration for operator-facing text in hours and minutes."""
    # Never round down a boundary violation in operator-facing evidence.
    total_minutes = max(0, int(minutes))
    if minutes > total_minutes:
        total_minutes += 1
    hours, remaining_minutes = divmod(total_minutes, 60)
    if hours and remaining_minutes:
        return f"{hours} giờ {remaining_minutes} phút"
    if hours:
        return f"{hours} giờ"
    return f"{remaining_minutes} phút"


def check_eligibility(
    req: AccessRequest,
    now: datetime,
    max_duration_minutes: int,
    excluded_safes: frozenset[str],
) -> CheckResult:
    if req.status.lower() != "pending":
        return CheckResult(NAME, False, f"trạng thái '{req.status}' không phải Pending", code="NOT_PENDING")
    if req.safe.lower() in excluded_safes:
        return CheckResult(NAME, False, f"safe '{req.safe}' thuộc danh sách không được auto-approve", code="EXCLUDED_SAFE")
    if req.end <= req.start:
        return CheckResult(NAME, False, "thời gian kết thúc không sau thời gian bắt đầu", code="INVALID_WINDOW")
    if req.end <= now:
        return CheckResult(NAME, False, "khoảng thời gian yêu cầu đã kết thúc", code="EXPIRED_WINDOW")
    minutes = (req.end - req.start).total_seconds() / 60
    end_horizon_minutes = (req.end - now).total_seconds() / 60
    if end_horizon_minutes > MAX_REQUEST_DURATION_MINUTES:
        return CheckResult(
            NAME,
            False,
            "thời điểm kết thúc request còn cách thời điểm đánh giá "
            f"{format_duration(end_horizon_minutes)}, vượt giới hạn 24 giờ",
            code="REQUEST_WINDOW_EXCEEDED",
            evidence={
                "request_end_horizon_minutes": end_horizon_minutes,
                "max_request_end_horizon_minutes": MAX_REQUEST_DURATION_MINUTES,
            },
        )
    # The policy limit and the requested length, as numbers, so a screen can show both
    # without reading them back out of ``detail``.
    duration = {"duration_minutes": minutes, "max_duration_minutes": max_duration_minutes}
    if minutes > max_duration_minutes:
        return CheckResult(
            NAME,
            False,
            f"thời lượng {format_duration(minutes)} vượt chính sách "
            f"{format_duration(max_duration_minutes)}",
            code="DURATION_EXCEEDED",
            evidence=duration,
        )
    return CheckResult(NAME, True, "đạt", code="ELIGIBLE", evidence=duration)
