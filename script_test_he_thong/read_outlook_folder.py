#!/usr/bin/env python3
"""Read a small sample of Outlook messages through Microsoft Graph (read-only)."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote, urlsplit

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

try:
    import httpx
except ImportError:
    httpx = None

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
GRAPH_SCOPE = ["https://graph.microsoft.com/.default"]
WELL_KNOWN_FOLDERS = {
    "inbox": "inbox",
    "drafts": "drafts",
    "sentitems": "sentitems",
    "deleteditems": "deleteditems",
    "junkemail": "junkemail",
    "outbox": "outbox",
    "archive": "archive",
}


class GraphError(Exception):
    """A safe-to-display Microsoft Graph error."""


def load_env_file() -> None:
    """Load this script folder's .env without overriding existing process env vars."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        raise RuntimeError(
            "Thiếu thư viện python-dotenv; hãy cài bằng: "
            "py -m pip install -r script_test_he_thong\\requirements.txt"
        ) from None

    env_path = Path(__file__).resolve().parent / ".env"
    load_dotenv(dotenv_path=env_path, override=False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Đọc email Microsoft 365 qua Graph bằng app-only (chỉ đọc)."
    )
    parser.add_argument(
        "--tenant-id",
        default=os.getenv("OUTLOOK_TENANT_ID"),
        help="Tenant ID/domain (hoặc đặt OUTLOOK_TENANT_ID).",
    )
    parser.add_argument(
        "--client-id",
        default=os.getenv("OUTLOOK_CLIENT_ID"),
        help="Application (client) ID (hoặc đặt OUTLOOK_CLIENT_ID).",
    )
    parser.add_argument(
        "--mailbox",
        default=os.getenv("OUTLOOK_MAILBOX"),
        help="Mailbox UPN/address or object ID (or set OUTLOOK_MAILBOX).",
    )
    folder_group = parser.add_mutually_exclusive_group()
    folder_group.add_argument(
        "--folder",
        default="inbox",
        help="Đường dẫn folder theo tên, ví dụ inbox/Approvals (mặc định: inbox).",
    )
    folder_group.add_argument("--folder-id", help="ID chính xác của folder Microsoft Graph.")
    parser.add_argument(
        "--limit", type=int, default=10, help="Số email tối đa, 1–1000 (mặc định: 10)."
    )
    parser.add_argument(
        "--preview-chars",
        type=int,
        default=300,
        help="Số ký tự tối đa hiển thị trong phần xem trước (mặc định: 300).",
    )
    parser.add_argument(
        "--list-folders",
        action="store_true",
        help="Liệt kê folder và ID để chọn đúng folder.",
    )
    args = parser.parse_args()
    if not 1 <= args.limit <= 1000:
        parser.error("--limit phải nằm trong khoảng 1–1000.")
    if not 0 <= args.preview_chars <= 5000:
        parser.error("--preview-chars phải nằm trong khoảng 0–5000.")
    if not args.tenant_id:
        parser.error("Thiếu tenant ID: đặt OUTLOOK_TENANT_ID hoặc dùng --tenant-id.")
    if not args.client_id:
        parser.error("Thiếu client ID: đặt OUTLOOK_CLIENT_ID hoặc dùng --client-id.")
    if not os.getenv("OUTLOOK_CLIENT_SECRET"):
        parser.error("Thiếu Secret Value: khai báo OUTLOOK_CLIENT_SECRET trong file .env.")
    if not args.mailbox:
        parser.error("Thiếu mailbox đích: đặt OUTLOOK_MAILBOX hoặc dùng --mailbox.")
    return args


def acquire_access_token(tenant_id: str, client_id: str, client_secret: str) -> str:
    """Acquire an app-only token. client_secret is the Secret VALUE, never the Secret ID."""
    try:
        import msal
    except ImportError:
        raise RuntimeError(
            "Thiếu thư viện MSAL; hãy cài bằng: "
            "py -m pip install -r script_test_he_thong\\requirements.txt"
        ) from None

    authority = f"https://login.microsoftonline.com/{tenant_id}"
    try:
        application = msal.ConfidentialClientApplication(
            client_id=client_id,
            authority=authority,
            client_credential=client_secret,
        )
        result = application.acquire_token_for_client(scopes=GRAPH_SCOPE)
    except Exception as exc:
        raise RuntimeError(
            f"Không lấy được app-only token ({type(exc).__name__}). "
            "Kiểm tra tenant/client ID và Secret Value còn hạn."
        ) from None

    access_token = result.get("access_token") if isinstance(result, dict) else None
    if not access_token:
        error_code = result.get("error", "unknown") if isinstance(result, dict) else "unknown"
        print(
            f"Xác thực app-only thất bại (mã lỗi: {error_code}). Kiểm tra Secret Value, "
            "Application permission Mail.Read và admin consent.",
            file=sys.stderr,
        )
        raise RuntimeError("Microsoft Entra không cấp access token.")
    return access_token


def _assert_graph_next_link(url: str) -> None:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "graph.microsoft.com"
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.startswith("/v1.0/")
        or parsed.fragment
    ):
        raise GraphError("Graph trả về liên kết phân trang không hợp lệ; đã dừng để bảo vệ token.")


def request_json(
    client: httpx.Client, url: str, params: dict[str, str] | None = None
) -> dict:
    request_url = url if url.startswith("https://") else f"{GRAPH_ROOT}{url}"
    try:
        response = client.get(request_url, params=params)
    except httpx.TimeoutException:
        raise GraphError("Yêu cầu Microsoft Graph hết thời gian chờ.") from None
    except httpx.RequestError as exc:
        raise GraphError(f"Không kết nối được Microsoft Graph ({type(exc).__name__}).") from None

    if response.is_error:
        error_code = "unknown"
        try:
            error = response.json().get("error", {})
            if isinstance(error, dict):
                error_code = str(error.get("code", "unknown"))
        except (ValueError, AttributeError):
            pass
        if response.status_code == 401:
            hint = "Token không hợp lệ/hết hạn; kiểm tra cấu hình ứng dụng."
        elif response.status_code == 403:
            hint = "Ứng dụng chưa được cấp Application permission Mail.Read/admin consent " \
                "hoặc mailbox nằm ngoài phạm vi được admin cho phép."
        elif response.status_code == 404:
            hint = "Không tìm thấy mailbox, folder hoặc tài nguyên được yêu cầu."
        else:
            hint = "Kiểm tra kết nối, quyền Graph và cấu hình tenant."
        raise GraphError(f"Microsoft Graph trả HTTP {response.status_code} ({error_code}). {hint}")

    try:
        payload = response.json()
    except ValueError:
        raise GraphError("Microsoft Graph trả về dữ liệu JSON không hợp lệ.") from None
    if not isinstance(payload, dict):
        raise GraphError("Microsoft Graph trả về cấu trúc dữ liệu không mong đợi.")
    return payload


def iter_collection(
    client: httpx.Client, endpoint: str, params: dict[str, str] | None = None
):
    url = endpoint
    first_page = True
    while url:
        if url.startswith("https://"):
            _assert_graph_next_link(url)
        payload = request_json(client, url, params if first_page else None)
        first_page = False
        items = payload.get("value", [])
        if not isinstance(items, list):
            raise GraphError("Graph trả về danh sách không hợp lệ.")
        yield from items
        url = payload.get("@odata.nextLink")
        if url is not None and not isinstance(url, str):
            raise GraphError("Graph trả về liên kết phân trang không hợp lệ.")


def mailbox_root(mailbox: str) -> str:
    return f"/users/{quote(mailbox, safe='')}"


def folder_by_id(client: httpx.Client, mailbox: str, folder_id: str) -> dict:
    encoded_id = quote(folder_id, safe="")
    return request_json(client, f"{mailbox_root(mailbox)}/mailFolders/{encoded_id}")


def matching_folder(client: httpx.Client, endpoint: str, display_name: str) -> dict | None:
    wanted = display_name.casefold()
    for folder in iter_collection(client, endpoint, {"$top": "100"}):
        if str(folder.get("displayName", "")).casefold() == wanted:
            return folder
    return None


def resolve_folder(client: httpx.Client, mailbox: str, folder_path: str) -> dict:
    parts = [part.strip() for part in folder_path.strip("/").split("/")]
    if not parts or any(not part for part in parts):
        raise GraphError("Đường dẫn folder rỗng hoặc không hợp lệ.")

    user_root = mailbox_root(mailbox)
    first = parts[0]
    well_known_id = WELL_KNOWN_FOLDERS.get(first.casefold())
    if well_known_id:
        current = folder_by_id(client, mailbox, well_known_id)
    else:
        current = matching_folder(client, f"{user_root}/mailFolders", first)
        if current is None:
            raise GraphError(f"Không tìm thấy folder cấp cao nhất tên '{first}'. Dùng --list-folders để xem tên/ID.")

    for part in parts[1:]:
        parent_id = current.get("id")
        if not parent_id:
            raise GraphError("Graph không trả folder ID nên không thể tìm folder con.")
        child_endpoint = f"{user_root}/mailFolders/{quote(str(parent_id), safe='')}/childFolders"
        current = matching_folder(client, child_endpoint, part)
        if current is None:
            raise GraphError(f"Không tìm thấy folder con tên '{part}'. Dùng --list-folders để xem tên/ID.")
    return current


def print_folders(client: httpx.Client, mailbox: str) -> None:
    print("Folder ID\tĐường dẫn")
    root = mailbox_root(mailbox)
    queue: list[tuple[str | None, str]] = [(None, "")]
    visited: set[str] = set()
    while queue:
        parent_id, parent_path = queue.pop(0)
        if parent_id is None:
            endpoint = f"{root}/mailFolders"
        else:
            endpoint = f"{root}/mailFolders/{quote(parent_id, safe='')}/childFolders"
        for folder in iter_collection(client, endpoint, {"$top": "100"}):
            folder_id = str(folder.get("id", ""))
            name = str(folder.get("displayName", "(không có tên)"))
            path = f"{parent_path}/{name}" if parent_path else name
            print(f"{folder_id}\t{path}")
            if folder_id and folder_id not in visited and int(folder.get("childFolderCount", 0) or 0) > 0:
                visited.add(folder_id)
                queue.append((folder_id, path))


def read_messages(client: httpx.Client, mailbox: str, folder: dict, limit: int):
    folder_id = quote(str(folder["id"]), safe="")
    endpoint = f"{mailbox_root(mailbox)}/mailFolders/{folder_id}/messages"
    params = {
        "$top": str(min(limit, 100)),
        "$orderby": "receivedDateTime desc",
        "$select": "subject,from,receivedDateTime,bodyPreview",
    }
    messages = []
    for message in iter_collection(client, endpoint, params):
        messages.append(message)
        if len(messages) >= limit:
            break
    return messages


def display_messages(messages: list[dict], preview_chars: int) -> None:
    if not messages:
        print("Folder không có email (hoặc không có email để hiển thị).")
        return
    print(f"\nĐọc được {len(messages)} email gần nhất:\n")
    for number, message in enumerate(messages, start=1):
        email_address = message.get("from", {}).get("emailAddress", {})
        sender_name = str(email_address.get("name", "")).strip()
        sender_address = str(email_address.get("address", "")).strip()
        sender = f"{sender_name} <{sender_address}>" if sender_name else sender_address or "(không rõ)"
        subject = str(message.get("subject") or "(không có tiêu đề)").replace("\r", " ").replace("\n", " ")
        received = str(message.get("receivedDateTime") or "(không rõ)")
        preview = re.sub(r"\s+", " ", str(message.get("bodyPreview") or "")).strip()
        if len(preview) > preview_chars:
            preview = preview[:preview_chars].rstrip() + "…"
        print(f"[{number}] {subject}")
        print(f"    Người gửi : {sender}")
        print(f"    Nhận lúc  : {received}")
        print(f"    Xem trước : {preview or '(không có nội dung xem trước)'}")


def main() -> int:
    try:
        load_env_file()
    except RuntimeError as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        return 1
    args = parse_args()
    try:
        if httpx is None:
            raise RuntimeError(
                "Thiếu thư viện httpx; hãy cài bằng: "
                "py -m pip install -r script_test_he_thong\\requirements.txt"
            )
        token = acquire_access_token(
            args.tenant_id, args.client_id, os.environ["OUTLOOK_CLIENT_SECRET"]
        )
        with httpx.Client(
            base_url=GRAPH_ROOT,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=30.0,
        ) as client:
            if args.list_folders:
                print_folders(client, args.mailbox)
                return 0
            folder = (
                folder_by_id(client, args.mailbox, args.folder_id)
                if args.folder_id
                else resolve_folder(client, args.mailbox, args.folder)
            )
            print(f"Mailbox: {args.mailbox}")
            print(f"Folder: {folder.get('displayName', '(không có tên)')}")
            messages = read_messages(client, args.mailbox, folder, args.limit)
            display_messages(messages, args.preview_chars)
        return 0
    except (GraphError, RuntimeError) as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nĐã hủy.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
