"""Mock tests for app-only Outlook Graph reads; never contacts Microsoft services."""

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote

import httpx

SCRIPT = Path(__file__).with_name("read_outlook_folder.py")
spec = importlib.util.spec_from_file_location("read_outlook_folder", SCRIPT)
reader = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(reader)


def graph_client(handler):
    return httpx.Client(base_url=reader.GRAPH_ROOT, transport=httpx.MockTransport(handler))


def test_app_only_token_uses_secret_value_and_default_scope(monkeypatch):
    instance = Mock()
    instance.acquire_token_for_client.return_value = {"access_token": "mock-token"}
    constructor = Mock(return_value=instance)
    monkeypatch.setitem(
        sys.modules,
        "msal",
        types.SimpleNamespace(ConfidentialClientApplication=constructor),
    )

    token = reader.acquire_access_token("tenant", "client", "secret-value")

    assert token == "mock-token"
    constructor.assert_called_once_with(
        client_id="client",
        authority="https://login.microsoftonline.com/tenant",
        client_credential="secret-value",
    )
    instance.acquire_token_for_client.assert_called_once_with(
        scopes=["https://graph.microsoft.com/.default"]
    )


def test_resolves_folder_and_reads_limited_messages_from_configured_mailbox():
    paths = []

    def handler(request):
        raw_path = request.url.raw_path.decode("ascii").split("?", 1)[0]
        paths.append(raw_path)
        if raw_path.endswith("/mailFolders/inbox"):
            data = {"id": "inbox-id", "displayName": "Inbox"}
        elif raw_path.endswith("/mailFolders/inbox-id/childFolders"):
            data = {"value": [{"id": "child/id", "displayName": "Approvals", "childFolderCount": 0}]}
        elif raw_path.endswith(f"/mailFolders/{quote('child/id', safe='')}/messages"):
            data = {
                "value": [
                    {"subject": "Newest", "from": {}, "receivedDateTime": "2026-12-03T10:00:00Z", "bodyPreview": ""},
                    {"subject": "Must not be returned", "from": {}, "receivedDateTime": "2026-12-03T09:00:00Z", "bodyPreview": ""},
                ]
            }
        else:
            return httpx.Response(404, json={"error": {"code": "NotFound"}}, request=request)
        return httpx.Response(200, json=data, request=request)

    with graph_client(handler) as client:
        folder = reader.resolve_folder(client, "shared+box@example.test", "Inbox/Approvals")
        messages = reader.read_messages(client, "shared+box@example.test", folder, 1)

    assert folder["id"] == "child/id"
    assert [message["subject"] for message in messages] == ["Newest"]
    assert any("/users/" in path and "%40example.test" in path for path in paths)
    assert any("shared" in path and "%2B" in path for path in paths)
    assert paths[-1].endswith(f"/mailFolders/{quote('child/id', safe='')}/messages")
    assert all("/me/" not in path for path in paths)


def test_auth_error_does_not_expose_secret(monkeypatch, capsys):
    secret = "never-print-this-secret"
    instance = Mock()
    instance.acquire_token_for_client.return_value = {
        "error": "invalid_client",
        "error_description": f"bad credential {secret}",
    }
    monkeypatch.setitem(
        sys.modules,
        "msal",
        types.SimpleNamespace(ConfidentialClientApplication=Mock(return_value=instance)),
    )

    try:
        reader.acquire_access_token("tenant", "client", secret)
    except RuntimeError as exc:
        assert secret not in str(exc)
    else:
        raise AssertionError("Expected token acquisition failure")
    captured = capsys.readouterr()
    assert secret not in captured.out
    assert secret not in captured.err


def test_mailbox_segment_is_url_encoded():
    assert reader.mailbox_root("user+tag@example.test") == "/users/user%2Btag%40example.test"
