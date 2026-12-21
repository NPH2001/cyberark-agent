import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import httpx

from app.models import ChangeRequest


class _DescriptionTextParser(HTMLParser):
    """Convert ITSupport's editor HTML to safe, readable plain text."""

    _BLOCK_TAGS = {
        "address", "article", "aside", "blockquote", "div", "dl", "dt", "dd",
        "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
        "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p",
        "pre", "section", "table", "tbody", "thead", "tfoot", "tr", "ul",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag == "br":
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            # Keep cells readable when a description contains a table.
            if self.parts and not self.parts[-1].endswith(("\n", " | ")):
                self.parts.append(" | ")
        elif tag in self._BLOCK_TAGS and self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"td", "th"}:
            if self.parts and not self.parts[-1].endswith(("\n", " | ")):
                self.parts.append(" | ")
        elif tag in self._BLOCK_TAGS:
            if self.parts and not self.parts[-1].endswith("\n"):
                self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _description_text(value: object) -> str:
    """Return description text without exposing upstream editor markup."""
    if value in (None, ""):
        return ""
    raw = str(value)
    parser = _DescriptionTextParser()
    parser.feed(raw)
    parser.close()
    text = "".join(parser.parts)
    # Normalize indentation/blank lines from Word/ServiceDesk editor HTML.
    lines = [re.sub(r"[ \\t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


class ITSupportResponseError(RuntimeError):
    """The upstream response is not a supported ITSupport API response."""


class ITSupportClient:
    """Read a change request from ITSupport without logging upstream data.

    ``base_url`` may include an API prefix (for example ``https://host/api/``).
    ``change_path`` is relative to that URL so the prefix is not accidentally
    discarded by a leading slash.  The API contract varies between ITSupport
    deployments, therefore authentication and the path are configurable.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        tz: ZoneInfo,
        timeout: float = 10.0,
        change_path: str = "api/v3/changes/{id}",
        auth_header: str = "authtoken",
        auth_scheme: str = "",
    ):
        self._tz = tz
        self._change_path = change_path.lstrip("/")
        # Avoid the common configuration mistake where both the base URL and
        # path contain the ServiceDesk ``api`` prefix (``/api/api/...``).
        base_path = urlsplit(base_url).path.rstrip("/")
        if base_path.endswith("/api"):
            if self._change_path == "api" or self._change_path.startswith("api/"):
                self._change_path = self._change_path[3:].lstrip("/")
        self._auth_header = auth_header
        self._auth_scheme = auth_scheme
        headers = {"Accept": "application/vnd.manageengine.sdp.v3+json"}
        if token:
            headers[auth_header] = f"{auth_scheme} {token}" if auth_scheme else token
        # A trailing slash makes a relative path preserve a base URL such as
        # https://itsupport.example/api instead of resolving to /changes/...
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            headers=headers,
            timeout=timeout,
        )

    def close(self) -> None:
        self._http.close()

    def _parse(self, value) -> datetime:
        if isinstance(value, (int, float)):
            # ServiceDesk Plus returns epoch milliseconds for Scheduled Start/End.
            seconds = value / 1000 if abs(value) >= 10_000_000_000 else value
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("ITSupport change timestamp is invalid")
        text = value.strip()
        # The API returns these fields as {"value": "1797422400000"}.
        # Convert numeric strings before attempting ISO-8601 parsing.
        try:
            numeric = float(text)
        except ValueError:
            numeric = None
        if numeric is not None:
            seconds = numeric / 1000 if abs(numeric) >= 10_000_000_000 else numeric
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        text = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=self._tz)

    @staticmethod
    def _payload(response: httpx.Response) -> dict:
        content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
        try:
            payload = response.json()
        except (json.JSONDecodeError, ValueError) as exc:
            raise ITSupportResponseError(
                "ITSupport returned non-JSON response "
                f"(HTTP {response.status_code}, content-type {content_type or 'unknown'})"
            ) from exc
        if isinstance(payload, dict):
            # Common API envelopes; never expose or retain the raw payload.
            for key in ("data", "change_request", "change", "result"):
                nested = payload.get(key)
                if isinstance(nested, dict):
                    return nested
            return payload
        raise ITSupportResponseError("ITSupport change response must be a JSON object")

    @classmethod
    def _value(cls, value):
        if isinstance(value, dict):
            for key in ("value", "name", "display_value"):
                if value.get(key) not in (None, ""):
                    return cls._value(value[key])
        return value

    @classmethod
    def _first(cls, data: dict, *names: str):
        for name in names:
            value = cls._value(data.get(name))
            if value not in (None, ""):
                return value
        return None

    def get(self, cr_id: str) -> ChangeRequest | None:
        try:
            path = self._change_path.format(id=quote(str(cr_id), safe=""))
        except KeyError as exc:
            raise ITSupportResponseError(
                "ITSUPPORT_CHANGE_PATH must contain the {id} placeholder"
            ) from exc
        response = self._http.get(path)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        d = self._payload(response)
        change_id = self._first(d, "id", "change_id", "changeId", "number")
        # ``status`` is the lifecycle stage (e.g. Implementing).  The
        # approval decision displayed by ITSupport is ``approval_status``.
        status = self._first(
            d, "approval_status", "approvalStatus", "approval_state",
            "status", "state", "status_name", "statusName",
        )
        start = self._first(
            d,
            # These are the UI's Scheduled Start field.
            "scheduled_start_time", "scheduled_start", "planned_start", "plannedStart",
            "start", "start_date", "startDate",
        )
        end = self._first(
            d,
            # These are the UI's Scheduled End field.
            "scheduled_end_time", "scheduled_end", "planned_end", "plannedEnd",
            "due_date", "dueDate", "end", "endDate",
        )
        if change_id is None or status is None or start is None or end is None:
            raise ITSupportResponseError("ITSupport change response is missing required fields")

        def strings(value) -> tuple[str, ...]:
            if not isinstance(value, list):
                return ()
            return tuple(str(item) for item in value if isinstance(item, (str, int, float)))

        if isinstance(d.get("changes"), list):
            matches = [item for item in d["changes"] if isinstance(item, dict)]
            d = next(
                (item for item in matches
                 if str(self._first(item, "id", "change_id", "changeId", "number")) == str(cr_id)),
                matches[0] if len(matches) == 1 else d,
            )
        approvals = d.get("approvals")
        normalized_approvals: tuple[dict[str, str], ...] = ()
        if isinstance(approvals, list):
            normalized_approvals = tuple(
                {str(k): str(v) for k, v in item.items() if k in {"role", "status", "name"}}
                for item in approvals if isinstance(item, dict)
            )
        return ChangeRequest(
            str(change_id), str(status), self._parse(start), self._parse(end),
            title=str(self._first(d, "title", "summary", "name") or ""),
            description=_description_text(self._first(d, "description")),
            requester=str(self._first(d, "requester", "requester_name") or ""),
            owner=str(self._first(d, "owner", "technician") or ""),
            implementer=str(self._first(d, "implementer") or ""),
            service=str(self._first(d, "service", "service_category") or ""),
            system=str(self._first(d, "system") or ""),
            environment=str(self._first(d, "environment") or ""),
            priority=str(self._first(d, "priority") or ""),
            risk=str(self._first(d, "risk") or ""),
            stakeholders=strings(d.get("stakeholders")),
            approvals=normalized_approvals,
        )
