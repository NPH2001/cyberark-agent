"""Bước 3: đối chiếu thời gian đặc quyền trên portal với CR trên ITSupport."""
from app.models import AccessRequest, ChangeRequest, CheckResult

NAME = "change_request"


def check_change_request(
    req: AccessRequest,
    cr_id: str,
    cr: ChangeRequest | None,
    approved_statuses: frozenset[str],
) -> CheckResult:
    if cr is None:
        return CheckResult(
            NAME, False, f"không tìm thấy CR {cr_id} trên ITSupport",
            source="itsupport", code="CR_NOT_FOUND",
        )
    if cr.status.lower() not in approved_statuses:
        return CheckResult(
            NAME, False, f"CR {cr_id} ở trạng thái '{cr.status}', chưa được duyệt",
            source="itsupport", code="CR_NOT_APPROVED",
        )
    # Scheduled Start/End của CR là biên bao hàm: CR 08-10h nhận PSM 08-09h
    # và 08-10h, nhưng từ 08-11h hoặc 07-09h đều phải chuyển người duyệt.
    evidence = {
        "psm_start": req.start.isoformat(),
        "psm_end": req.end.isoformat(),
        "scheduled_start": cr.start.isoformat(),
        "scheduled_end": cr.end.isoformat(),
        # Giữ các key cũ để không làm hỏng consumer đã tích hợp.
        "request_start": req.start.isoformat(),
        "request_end": req.end.isoformat(),
        "cr_start": cr.start.isoformat(),
        "cr_end": cr.end.isoformat(),
    }
    if cr.end <= cr.start:
        return CheckResult(
            NAME,
            False,
            f"cửa sổ Scheduled Start/End của CR {cr_id} không hợp lệ",
            source="itsupport", code="CR_INVALID_WINDOW", evidence=evidence,
        )

    start_within_window = cr.start <= req.start <= cr.end
    end_within_window = cr.start <= req.end <= cr.end
    evidence.update({
        "start_within_window": start_within_window,
        "end_within_window": end_within_window,
    })
    if not (start_within_window and end_within_window):
        return CheckResult(
            NAME,
            False,
            f"thời gian PSM {req.start:%d/%m %H:%M}-{req.end:%H:%M} vượt cửa sổ "
            f"Scheduled Start/End của CR {cr.start:%d/%m %H:%M}-{cr.end:%H:%M}",
            source="itsupport", code="CR_WINDOW_MISMATCH", evidence=evidence,
        )
    return CheckResult(
        NAME, True, f"thời gian PSM nằm trong cửa sổ Scheduled Start/End của CR {cr_id}",
        source="itsupport", code="CR_WINDOW_MATCH", evidence=evidence,
    )
