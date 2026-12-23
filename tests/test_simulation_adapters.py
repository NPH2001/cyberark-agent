import asyncio
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.adapters.cyberark import CyberArkClient
from app.adapters.itsupport import ITSupportClient
from simulator.fake_cyberark import app as fake_cyberark_app
from simulator.fake_itsupport import app as fake_itsupport_app


class SyncASGITransport(httpx.BaseTransport):
    """Bridge httpx's async-only ASGI transport to sync clients."""

    def __init__(self, app):
        self._async_transport = httpx.ASGITransport(app=app)

    def handle_request(self, request):
        async def send_request():
            response = await self._async_transport.handle_async_request(request)
            content = await response.aread()
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                content=content,
                request=request,
                extensions=response.extensions,
            )

        return asyncio.run(send_request())

    def close(self):
        asyncio.run(self._async_transport.aclose())


@pytest.fixture
def fake_clients():
    from simulator.fake_cyberark import state

    state.reset()
    # httpx.ASGITransport is async-only in httpx 0.28. Use an explicit
    # synchronous transport adapter so these tests exercise the real clients.
    cyberark = CyberArkClient(
        "http://fake", "simulation-user", "simulation-password", timeout=2,
        transport=SyncASGITransport(fake_cyberark_app),
    )
    itsupport = ITSupportClient(
        "http://its", "simulation-token", ZoneInfo("UTC"), timeout=2,
        change_path="changes/{id}", auth_header="Authorization", auth_scheme="Bearer",
    )
    itsupport._http.close()
    itsupport._http = httpx.Client(
        transport=SyncASGITransport(fake_itsupport_app),
        base_url="http://its/",
        headers={"Authorization": "Bearer simulation-token"},
        timeout=2,
    )
    return cyberark, itsupport


def test_fake_cyberark_lists_and_confirms(fake_clients):
    cyberark, _ = fake_clients
    pending = cyberark.list_pending()
    assert {request.id for request in pending} >= {"req-approve-001", "req-vague-001"}

    request = cyberark.get_request("req-approve-001")
    assert request.status == "Pending"
    cyberark.approve(request.id, "simulation approval")
    assert cyberark.get_request(request.id).status == "Confirmed"


def test_fake_cyberark_rejects_once_and_reports_failures(fake_clients):
    from simulator.fake_cyberark import state

    cyberark, _ = fake_clients
    cyberark.reject("req-vague-001", "Không đủ căn cứ")
    assert cyberark.get_request("req-vague-001").status == "Rejected"
    assert state.requests["req-vague-001"].reject_count == 1
    assert state.requests["req-vague-001"].last_reject_reason == "Không đủ căn cứ"
    with pytest.raises(httpx.HTTPStatusError):
        cyberark.reject("req-vague-001", "lần 2")
    state.faults["reject"] = "http_500"
    with pytest.raises(httpx.HTTPStatusError):
        cyberark.reject("req-approve-001", "lỗi")
    assert state.requests["req-approve-001"].status == "Pending"


def test_fake_itsupport_returns_change(fake_clients):
    _, itsupport = fake_clients
    change = itsupport.get("123456")
    assert change is not None
    assert change.id == "123456"
    assert change.status == "Approved"
    assert change.title == ""
    assert change.stakeholders == ()


def test_fake_itsupport_returns_none_for_unknown_change(fake_clients):
    _, itsupport = fake_clients
    assert itsupport.get("does-not-exist") is None


def test_itsupport_preserves_api_prefix():
    client = ITSupportClient("https://its.example/api", "token", ZoneInfo("UTC"))
    assert str(client._http.base_url) == "https://its.example/api/"
    assert client._http.headers["authtoken"] == "token"
    assert client._change_path == "v3/changes/{id}"
    client.close()


def test_itsupport_does_not_duplicate_api_prefix():
    client = ITSupportClient(
        "https://its.example/api", "token", ZoneInfo("UTC"),
        change_path="api/v3/changes/{id}",
    )
    assert client._change_path == "v3/changes/{id}"
    client.close()


def test_itsupport_parses_timestamps_with_timezone(fake_clients):
    _, itsupport = fake_clients
    change = itsupport.get("123456")
    assert change.start.tzinfo is not None
    assert change.end.tzinfo is not None


def test_itsupport_uses_approved_status_and_millisecond_schedule():
    client = ITSupportClient("http://its", "token", ZoneInfo("UTC"))
    payload = {
        "id": "11046",
        "status": {"name": "Implementing"},
        "approval_status": {"name": "Approved"},
        "scheduled_start_time": {"value": "1797422400000"},
        "scheduled_end_time": {"value": "1797427800000"},
        "description": "<div><p>Kính gửi Anh Chị,</p><table><tr><td>Nội dung</td><td>Cập nhật sector 1003</td></tr></table></div>",
    }
    response = httpx.Response(200, json={"response_status": {"status_code": 2000}, "change": payload})
    client._http.close()
    client._http = httpx.Client(
        transport=httpx.MockTransport(lambda request: response),
        base_url="http://its/",
    )
    change = client.get("11046")
    assert change.status == "Approved"
    assert change.start.isoformat() == "2026-12-16T12:00:00+00:00"
    assert change.end.isoformat() == "2026-12-16T13:30:00+00:00"
    assert change.description == "Kính gửi Anh Chị,\nNội dung | Cập nhật sector 1003"
    client.close()


def test_passwordvault_base_url_is_normalized():
    client = CyberArkClient("https://pvwa.example/PasswordVault", "u", "p")
    request = client._http.build_request("GET", "/PasswordVault/API/IncomingRequests")
    assert str(request.url) == "https://pvwa.example/PasswordVault/API/IncomingRequests"
    client.close()


def test_verified_tls_rejects_ip_with_host_header():
    with pytest.raises(ValueError, match="TLS SNI"):
        CyberArkClient(
            "https://10.32.13.177",
            "u",
            "p",
            host_header="pas2.abbank.vn",
        )
