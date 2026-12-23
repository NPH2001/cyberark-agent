import ipaddress
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

from app.models import AccessRequest


def _normalize_base_url(base_url: str) -> str:
    """Accept the PVWA host or a legacy ``/PasswordVault`` base URL."""
    parsed = urlsplit(base_url.rstrip("/"))
    path = parsed.path.rstrip("/")
    if path.lower() == "/passwordvault" or path.lower().startswith("/passwordvault/"):
        parsed = parsed._replace(path="", query="", fragment="")
    return urlunsplit(parsed).rstrip("/")


class CyberArkClient:
    """PVWA REST. Endpoint/field là giả định (IncomingRequests) — kiểm tra với phiên bản PVWA thực tế."""

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        timeout: float = 15.0,
        verify_tls: bool = True,
        host_header: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        self._username = username
        self._password = password
        normalized_url = _normalize_base_url(base_url)
        parsed_url = urlsplit(normalized_url)
        if verify_tls and host_header and parsed_url.scheme == "https":
            try:
                ipaddress.ip_address(parsed_url.hostname or "")
            except ValueError:
                is_ip = False
            else:
                is_ip = True
            if is_ip:
                raise ValueError(
                    "CYBERARK_BASE_URL uses an IP with TLS verification enabled; "
                    "use the PVWA DNS name (or a certificate containing the IP SAN) "
                    "because Host header does not change TLS SNI"
                )
        # Host header selects the PVWA virtual host for HTTP routing. TLS still
        # uses the URL hostname, so verified HTTPS connections must use a DNS
        # URL whose certificate matches that hostname.
        headers = {"Host": host_header} if host_header else None
        self._http = httpx.Client(
            base_url=normalized_url,
            headers=headers,
            timeout=timeout,
            verify=verify_tls,
            transport=transport,
        )
        self._token: str | None = None

    def _auth(self) -> dict[str, str]:
        if not self._token:
            r = self._http.post(
                "/PasswordVault/API/auth/CyberArk/Logon",
                json={"username": self._username, "password": self._password},
            )
            r.raise_for_status()
            token = r.json()
            if isinstance(token, dict):
                token = token.get("CyberArkLogonResult") or token.get("token")
            if not isinstance(token, str) or not token:
                raise ValueError("CyberArk logon response did not contain a token")
            self._token = token
        return {"Authorization": self._token}

    def close(self) -> None:
        self._http.close()

    def _request_with_refresh(self, method: str, path: str, **kwargs) -> httpx.Response:
        response = self._http.request(method, path, headers=self._auth(), **kwargs)
        if response.status_code == 401:
            self._token = None
            response = self._http.request(method, path, headers=self._auth(), **kwargs)
        return response

    @staticmethod
    def _to_request(d: dict) -> AccessRequest:
        def ts(v) -> datetime:
            if v is None:
                raise ValueError("CyberArk request is missing an access timestamp")
            return datetime.fromtimestamp(int(v), tz=UTC)

        account_details = d.get("AccountDetails") or {}
        properties = account_details.get("Properties") or {}
        raw_status = d.get("Status", d.get("status", ""))
        # PVWA's IncomingRequests endpoint uses numeric status codes while the
        # rest of the agent evaluates the stable Pending/Confirmed names.
        status_names = {1: "Pending", 2: "Confirmed", 3: "Rejected", 4: "Expired"}
        status = status_names.get(raw_status, str(raw_status))
        return AccessRequest(
            id=str(d.get("RequestID", d.get("requestId", ""))),
            requester=d.get("RequestorUserName", d.get("requestor", "")),
            safe=d.get("SafeName", d.get("safeName", "")),
            account=d.get("accountName") or properties.get("UserName") or properties.get("Name", ""),
            reason=d.get("UserReason") or d.get("RequestorReason") or d.get("requestorReason", ""),
            start=ts(d.get("AccessFrom", d.get("accessFrom"))),
            end=ts(d.get("AccessTo", d.get("accessTo"))),
            status=status,
            requester_full_name=d.get("RequestorFullName", ""),
            operation=d.get("Operation", ""),
            access_type=d.get("AccessType", ""),
            status_title=d.get("StatusTitle", ""),
            target_address=properties.get("Address", ""),
            platform=properties.get("PlatformName", ""),
            policy_id=properties.get("PolicyID", ""),
            confirmation_count=d.get("ConfirmationsLeft"),
        )

    def get_request(self, request_id: str) -> AccessRequest:
        safe_id = quote(request_id, safe="")
        r = self._request_with_refresh(
            "GET", f"/PasswordVault/API/IncomingRequests/{safe_id}"
        )
        r.raise_for_status()
        return self._to_request(r.json())

    def list_pending(self) -> list[AccessRequest]:
        r = self._request_with_refresh(
            "GET", "/PasswordVault/API/IncomingRequests", params={"onlywaiting": "true"}
        )
        r.raise_for_status()
        payload = r.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("IncomingRequests"), list):
            raise ValueError("CyberArk pending response has an invalid schema")
        return [self._to_request(x) for x in payload["IncomingRequests"]]

    def approve(self, request_id: str, comment: str) -> None:
        safe_id = quote(request_id, safe="")
        r = self._request_with_refresh(
            "POST",
            f"/PasswordVault/API/IncomingRequests/{safe_id}/Confirm",
            json={"reason": comment},
        )
        r.raise_for_status()

    def reject(self, request_id: str, comment: str) -> None:
        """Reject an incoming request (same body shape as Confirm; verify on the PVWA)."""
        safe_id = quote(request_id, safe="")
        r = self._request_with_refresh(
            "POST",
            f"/PasswordVault/API/IncomingRequests/{safe_id}/Reject",
            json={"reason": comment},
        )
        r.raise_for_status()
