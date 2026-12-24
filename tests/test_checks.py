from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.evaluator import Evaluator
from app.models import AccessRequest, ChangeRequest, Outcome

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
NOW = datetime(2026, 11, 27, 7, 0, tzinfo=TZ)


def at(h):
    return datetime(2026, 11, 27, h, 0, tzinfo=TZ)


class FakeITSupport:
    def __init__(self, cr=None, boom=False):
        self.cr, self.boom = cr, boom

    def get(self, cr_id):
        if self.boom:
            raise TimeoutError
        return self.cr


def make(reason, start=8, end=9, status="Pending", safe="App_Safe"):
    return AccessRequest("1", "u", safe, "root", reason, at(start), at(end), status)


def ev(cr=None, boom=False):
    return Evaluator(FakeITSupport(cr, boom), lambda: NOW, 240, frozenset({"root_safe"}), frozenset({"approved"}))


GOOD_CR = ChangeRequest("123456", "Approved", at(8), at(10))
CR_REASON = "Thực hiện golive theo change 123456 để xử lý lỗi trên service ứng dụng"


def test_ch_reference_is_extracted_for_itsupport_lookup():
    decision = ev(GOOD_CR).evaluate(make("Thực hiện theo CR CH-123456 để restart service nginx"))
    assert decision.evidence.itsupport.reference_id == "123456"


def test_cr_window_inside_ok_for_narrower_psm_window():
    decision = ev(GOOD_CR).evaluate(make(CR_REASON, 8, 9))
    assert decision.outcome is Outcome.APPROVE
    check = next(item for item in decision.checks if item.name == "change_request")
    assert check.code == "CR_WINDOW_MATCH"
    assert check.evidence["psm_start"] == at(8).isoformat()
    assert check.evidence["scheduled_end"] == at(10).isoformat()


def test_cr_window_inside_ok_when_psm_matches_cr_exactly():
    assert ev(GOOD_CR).evaluate(make(CR_REASON, 8, 10)).outcome is Outcome.APPROVE


def test_cr_window_exceeded_escalates():
    d = ev(GOOD_CR).evaluate(make(CR_REASON, 8, 11))
    assert d.outcome is Outcome.ESCALATE and any("vượt cửa sổ Scheduled Start/End" in r for r in d.reasons)
    assert d.evidence.itsupport.change_request is GOOD_CR
    check = next(item for item in d.checks if item.name == "change_request")
    assert check.evidence["start_within_window"] is True
    assert check.evidence["end_within_window"] is False


def test_cr_window_start_outside_is_reported_separately():
    request = make(CR_REASON, 7, 9)
    decision = ev(GOOD_CR).evaluate(request)
    check = next(item for item in decision.checks if item.name == "change_request")
    assert decision.outcome is Outcome.ESCALATE
    assert check.code == "CR_WINDOW_MISMATCH"
    assert check.evidence["start_within_window"] is False
    assert check.evidence["end_within_window"] is True


def test_invalid_cr_window_fails_closed():
    invalid_cr = ChangeRequest("123456", "Approved", at(10), at(8))
    decision = ev(invalid_cr).evaluate(make(CR_REASON, 8, 9))
    check = next(item for item in decision.checks if item.name == "change_request")
    assert decision.outcome is Outcome.ESCALATE
    assert check.code == "CR_INVALID_WINDOW"


def test_cr_not_found_or_not_approved():
    assert ev(None).evaluate(make(CR_REASON)).outcome is Outcome.ESCALATE
    bad = ChangeRequest("123456", "Draft", at(8), at(10))
    assert ev(bad).evaluate(make(CR_REASON)).outcome is Outcome.ESCALATE


def test_vague_reason_escalates():
    assert ev().evaluate(make("cần quyền root")).outcome is Outcome.ESCALATE
    assert ev().evaluate(make("fix hệ thống giúp em với nhé")).outcome is Outcome.ESCALATE


def test_specific_reason_without_cr_ok():
    r = "restart service nginx do lỗi timeout port 443"
    assert ev().evaluate(make(r)).outcome is Outcome.APPROVE


def test_not_pending_excluded_safe_expired():
    assert ev(GOOD_CR).evaluate(make(CR_REASON, status="Confirmed")).outcome is Outcome.ESCALATE
    assert ev(GOOD_CR).evaluate(make(CR_REASON, safe="Root_Safe")).outcome is Outcome.ESCALATE
    assert ev(GOOD_CR).evaluate(make(CR_REASON, 5, 6)).outcome is Outcome.ESCALATE  # đã qua


def test_duration_over_policy_escalates():
    wide_cr = ChangeRequest("123456", "Approved", at(8), at(8) + timedelta(hours=10))
    req = AccessRequest("1", "u", "S", "a", CR_REASON, at(8), at(8) + timedelta(hours=6), "Pending")
    assert ev(wide_cr).evaluate(req).outcome is Outcome.ESCALATE


def test_duration_format_uses_hours_and_omits_zero_minutes():
    from app.checks.eligibility import format_duration

    assert format_duration(2920) == "48 giờ 40 phút"
    assert format_duration(2880) == "48 giờ"
    assert format_duration(45) == "45 phút"


def test_request_end_horizon_more_than_24_hours_escalates():
    req = AccessRequest(
        "1", "u", "S", "a", "restart service nginx do lỗi timeout port 443",
        NOW + timedelta(hours=1), NOW + timedelta(hours=25), "Pending",
    )
    decision = ev().evaluate(req)
    check = next(item for item in decision.checks if item.name == "eligibility")
    assert decision.outcome is Outcome.ESCALATE
    assert check.code == "REQUEST_WINDOW_EXCEEDED"
    assert check.evidence["request_end_horizon_minutes"] == 25 * 60
    assert "25 giờ" in check.detail
    assert "1500 phút" not in check.detail


def test_request_duration_more_than_24_hours_escalates():
    req = AccessRequest(
        "1", "u", "S", "a", "restart service nginx do lỗi timeout port 443",
        NOW, NOW + timedelta(hours=24, minutes=1), "Pending",
    )
    decision = ev().evaluate(req)
    check = next(item for item in decision.checks if item.name == "eligibility")
    assert decision.outcome is Outcome.ESCALATE
    assert check.code == "REQUEST_WINDOW_EXCEEDED"
    assert "24 giờ 1 phút" in check.detail


def test_request_duration_at_24_hours_is_allowed_by_request_window():
    req = AccessRequest("1", "u", "S", "a", "restart service nginx do lỗi timeout port 443", NOW, NOW + timedelta(hours=24), "Pending")
    decision = ev().evaluate(req)
    check = next(item for item in decision.checks if item.name == "eligibility")
    assert check.code == "DURATION_EXCEEDED"
    assert "24 giờ" in check.detail
    assert "0 phút" not in check.detail
    assert check.evidence == {"duration_minutes": 24 * 60, "max_duration_minutes": 240}


def test_eligible_request_reports_its_duration_against_the_policy():
    decision = ev().evaluate(make("restart service nginx do lỗi timeout port 443", 8, 9))
    check = next(item for item in decision.checks if item.name == "eligibility")
    assert check.code == "ELIGIBLE"
    assert check.evidence == {"duration_minutes": 60, "max_duration_minutes": 240}


def test_failures_before_duration_carry_no_duration_evidence():
    check = next(c for c in ev().evaluate(make(CR_REASON, status="Confirmed")).checks if c.name == "eligibility")
    assert check.code == "NOT_PENDING"
    assert check.evidence is None


def test_backup_reason_with_db_and_t24_is_understandable():
    decision = ev().evaluate(make("Thay đổi cấu hình backup cho DB T24"))
    check = next(item for item in decision.checks if item.name == "reason")
    assert decision.outcome is Outcome.APPROVE
    assert check.code == "REASON_SPECIFIC"


def test_reason_does_not_accept_purpose_substrings():
    for reason in (
        "restart application download files from server",
        "restart application domain configuration files",
    ):
        decision = ev().evaluate(make(reason))
        check = next(item for item in decision.checks if item.name == "reason")
        assert decision.outcome is Outcome.ESCALATE
        assert check.code == "REASON_INCOMPLETE"


def test_backup_reason_with_explicit_purpose_is_accepted():
    decision = ev().evaluate(make("Thay đổi cấu hình backup cho cơ sở dữ liệu T24 để khắc phục lỗi sao lưu"))
    assert decision.outcome is Outcome.APPROVE


def test_backup_alone_is_not_a_specific_target():
    decision = ev().evaluate(make("backup backup cho routine maintenance request"))
    check = next(item for item in decision.checks if item.name == "reason")
    assert decision.outcome is Outcome.ESCALATE
    assert check.code == "REASON_INCOMPLETE"


def test_operational_environment_labels_are_allowed():
    decision = ev().evaluate(make("restart svc nginx trên prod do timeout port 443"))
    assert decision.outcome is Outcome.APPROVE


def test_external_failure_fails_closed():
    decision = ev(boom=True).evaluate(make(CR_REASON))
    assert decision.outcome is Outcome.ESCALATE
    assert decision.evidence.itsupport.retrieval.value == "unavailable"
    assert decision.evidence.itsupport.error_code == "TimeoutError"


def test_evaluation_keeps_allowlisted_itsupport_evidence():
    decision = ev(GOOD_CR).evaluate(make(CR_REASON))
    evidence = decision.evidence
    assert evidence.itsupport.retrieval.value == "found"
    assert evidence.itsupport.change_request.id == "123456"
    assert evidence.itsupport.change_request.description == ""
    assert len(evidence.snapshot_fingerprint) == 64


def test_evaluation_marks_missing_change_request():
    decision = ev(None).evaluate(make(CR_REASON))
    assert decision.evidence.itsupport.retrieval.value == "not_found"
    assert decision.evidence.itsupport.reference_id == "123456"
