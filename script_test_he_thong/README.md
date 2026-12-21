# Kiểm tra đọc email Outlook bằng Microsoft Graph

Công cụ độc lập để đọc email mới nhất từ một folder trong Microsoft 365/Exchange Online bằng **app-only (client credentials)**. Không cần Outlook desktop hoặc đăng nhập tương tác. Script chỉ đọc; không gửi, sửa, di chuyển hay xóa email. Mặc định chỉ in người gửi, tiêu đề, thời gian nhận và tối đa 300 ký tự preview.

> Chỉ dùng với mailbox được quản trị viên cho phép. Preview có thể chứa dữ liệu nhạy cảm. Secret Value và access token không được in ra terminal.

## Cấu hình cần có

Trong Microsoft Entra App Registration:

1. Tenant ID và Application (client) ID.
2. Tạo **client secret** và sao chép ngay **Value**. Secret Value thường chỉ hiện một lần. **Secret ID không dùng để xác thực**; đây chỉ là định danh metadata của secret.
3. Microsoft Graph → **Application permissions** → `Mail.Read`, sau đó cần admin consent.
4. Yêu cầu quản trị viên giới hạn quyền ứng dụng đúng mailbox cần đọc bằng Exchange Online Application RBAC. Các quyền Graph Application đã cấp ở Entra ID có thể cộng dồn với phạm vi RBAC; để giới hạn thật sự, quản trị viên cần cấu hình đúng mô hình quyền và tránh để một grant `Mail.Read` tenant-wide làm vô hiệu mục tiêu giới hạn mailbox. Xác nhận phạm vi truy cập thực tế với admin trước khi chạy.
5. Mailbox đích dạng UPN/email hoặc object ID.

Application permission chạy dưới danh tính ứng dụng, không phải người dùng; vì vậy cần cấu hình mailbox đích rõ ràng. `Mail.Read` Application có thể cấp quyền rộng toàn tenant nếu không được giới hạn. Script không tự cấp quyền, admin consent, hoặc phạm vi mailbox.

## File `.env`

Trong thư mục `script_test_he_thong`, copy `.env.example` thành `.env`, rồi điền các giá trị:

```dotenv
OUTLOOK_TENANT_ID=<TENANT_ID>
OUTLOOK_CLIENT_ID=<APPLICATION_CLIENT_ID>
OUTLOOK_CLIENT_SECRET=<SECRET_VALUE>
OUTLOOK_MAILBOX=mailbox@example.com
```

`OUTLOOK_CLIENT_SECRET` phải là **Value**, không phải Secret ID. Giữ bí mật này an toàn; không gửi trong chat, không đưa vào mã nguồn hoặc command line. `.env` đã được ignore bởi Git. Không commit file chứa secret. Nếu tổ chức có secret store phù hợp, hãy ưu tiên dùng thay cho file cục bộ dạng plaintext.

Script tự load `.env` nằm cạnh `read_outlook_folder.py`; biến môi trường đã có sẵn sẽ được ưu tiên hơn giá trị trong file. File `.env.example` chỉ chứa placeholder.

## Cài đặt và chạy trên Windows PowerShell

Mở PowerShell tại thư mục gốc `D:\CyberArk-AI-Approver`:

```powershell
py -m venv .venv-outlook-test
.\.venv-outlook-test\Scripts\Activate.ps1
py -m pip install -r .\script_test_he_thong\requirements.txt
# Chỉ tạo .env từ mẫu nếu file chưa tồn tại (tránh ghi đè cấu hình hiện có).
if (-not (Test-Path .\script_test_he_thong\.env)) {
    Copy-Item .\script_test_he_thong\.env.example .\script_test_he_thong\.env
}
# Mở script_test_he_thong\.env; điền SECRET VALUE và mailbox nếu còn thiếu.

# Đọc 10 email mới nhất trong Inbox của mailbox đã cấu hình
py .\script_test_he_thong\read_outlook_folder.py

# Liệt kê folder và ID
py .\script_test_he_thong\read_outlook_folder.py --list-folders

# Đọc email từ folder con
py .\script_test_he_thong\read_outlook_folder.py --folder "Inbox/Approvals" --limit 20

# Chỉ định folder bằng ID nếu tên bị trùng
py .\script_test_he_thong\read_outlook_folder.py --folder-id "<FOLDER_ID>" --limit 5

# Tắt phần preview
py .\script_test_he_thong\read_outlook_folder.py --folder "Inbox/Approvals" --preview-chars 0
```

Không có bước xác thực tương tác. Nếu client secret hết hạn hoặc cấu hình chưa đúng, hãy tạo/luân chuyển secret theo quy trình của tổ chức và cập nhật `.env` an toàn.

### Tham số

- `--tenant-id`, `--client-id`, `--mailbox`: tùy chọn ghi đè giá trị tương ứng trong `.env`/môi trường.
- `--folder`: tên/path folder, mặc định `inbox`; folder con phân cách bằng `/`.
- `--folder-id`: dùng ID chính xác thay cho `--folder`.
- `--list-folders`: liệt kê folder và ID trong mailbox đã cấu hình.
- `--limit`: tối đa 1–1000 email, mặc định 10.
- `--preview-chars`: giới hạn preview 0–5000 ký tự, mặc định 300.
- `--help`: xem trợ giúp.

## Lỗi thường gặp

- **Missing tenant/client/secret/mailbox**: kiểm tra đủ bốn giá trị `OUTLOOK_TENANT_ID`, `OUTLOOK_CLIENT_ID`, `OUTLOOK_CLIENT_SECRET`, `OUTLOOK_MAILBOX` trong `.env`.
- **`invalid_client` / lỗi lấy token**: xác nhận dùng Secret **Value** còn hạn, đúng tenant ID và client ID; không dùng Secret ID.
- **HTTP 401**: token không được Graph chấp nhận; kiểm tra app registration và tenant.
- **HTTP 403**: kiểm tra Application permission `Mail.Read`, admin consent và mailbox có nằm trong phạm vi Exchange được phép của app không.
- **HTTP 404 / không tìm thấy mailbox**: kiểm tra `OUTLOOK_MAILBOX` (UPN/email hoặc object ID) và quyền truy cập.
- **Không tìm thấy folder**: chạy `--list-folders`, dùng đúng tên/path hoặc ID.

## Giới hạn

- Hỗ trợ mailbox Microsoft 365/Exchange Online qua Microsoft Graph; không hỗ trợ PST hoặc Exchange on-premises.
- Thư được đọc trong mailbox được chỉ định bởi `OUTLOOK_MAILBOX`; mailbox scope vẫn do tenant admin cấu hình, không chỉ dựa vào giá trị này.
- Token không được ghi ra file; script không cache token.
