# Báo cáo kiểm tra API CyberArk

- **Mục tiêu:** `10.32.13.177`
- **Hostname:** `pas2.abbank.vn`
- **Ngày kiểm tra:** 2026-12-14
- **Phạm vi:** Kiểm tra kết nối và thăm dò các API theo hướng chỉ đọc
- **Nguồn cấu hình:** File `.env` cục bộ

## 1. Kết quả kết nối

- Host `10.32.13.177` phân giải đúng với hostname `pas2.abbank.vn`.
- Cổng `443`: đang mở và phản hồi.
- Cổng `80`, `8080`, `8443`: không truy cập được hoặc bị lọc.
- Máy chủ phản hồi là **Microsoft IIS 10.0**.
- Endpoint đăng nhập CyberArk phản hồi thành công:
  - `POST /PasswordVault/API/auth/CyberArk/Logon`
  - HTTP `200`

### TLS

Chứng thư TLS hiện không được hệ thống kiểm tra tin cậy (`unable to get local issuer certificate`). Một lần kiểm tra kết nối trước đó đã bỏ qua xác minh chứng thư chỉ để xác định khả năng kết nối; không nên dùng cách này trong production. Cần cài CA nội bộ phù hợp vào trust store hoặc cấu hình chứng thư hợp lệ.

## 2. Các API đã phát hiện

| Endpoint | Phương thức | HTTP | Nhận xét |
|---|---:|---:|---|
| `/PasswordVault/API/IncomingRequests?onlywaiting=true` | GET | 200 | Có quyền đọc danh sách access request đang chờ |
| `/PasswordVault/API/Accounts?limit=1` | GET | 200 | Có quyền truy vấn Accounts; không ghi dữ liệu tài khoản vào báo cáo |
| `/PasswordVault/API/Safes?limit=1` | GET | 200 | Có quyền truy vấn Safes; không ghi dữ liệu Safe vào báo cáo |
| `/PasswordVault/API/Users?limit=1` | GET | 403 | Tài khoản không có quyền |
| `/PasswordVault/API/Roles?limit=1` | GET | 404 | Endpoint không tồn tại tại đường dẫn này |
| `/PasswordVault/API/Platforms?limit=1` | GET | 500 | Máy chủ trả lỗi nội bộ; cần kiểm tra log PVWA và mapping theo phiên bản |
| `/PasswordVault/API/ComponentsMonitoring` | GET | 404 | Endpoint không tồn tại tại đường dẫn này |
| `/PasswordVault/API/Server` | GET | 200 | Endpoint phản hồi |
| `/PasswordVault/API/DirectoryServices` | GET | 404 | Endpoint không tồn tại tại đường dẫn này |
| `/PasswordVault/API/Discovery` | GET | 404 | Endpoint không tồn tại tại đường dẫn này |

## 3. Vấn đề cấu hình phát hiện

1. Adapter tự nối thêm `/PasswordVault/API/...`, vì vậy base URL phải là host PVWA, không phải URL logon. Cấu hình IP đã được dùng để thăm dò kết nối:

   `CYBERARK_BASE_URL=https://10.32.13.177`

   `CYBERARK_HOST_HEADER=pas2.abbank.vn`

   `CYBERARK_HOST_HEADER` chỉ giúp IIS/load balancer định tuyến virtual host ở tầng HTTP. Khi dùng URL IP với `CYBERARK_VERIFY_TLS=true`, TLS vẫn xác minh IP/SNI nên chứng thư phải có IP SAN; khuyến nghị dùng URL hostname `pas2.abbank.vn` với CA nội bộ phù hợp. Không nên tắt xác minh TLS trong production.

2. Biến `API_KEY` đang thiếu trong `.env`, trong khi [app/config.py](../app/config.py) bắt buộc phải có biến này. Ứng dụng FastAPI sẽ không khởi động đầy đủ nếu thiếu biến này.

3. `ITSUPPORT_BASE_URL` vẫn đang trỏ tới `https://itsupport.example.com/api`, chưa phải địa chỉ ITSupport thật.

4. Cần xử lý chứng thư TLS trước khi đưa kết nối vào production; không nên tắt xác minh TLS.

## 4. Phạm vi thao tác đã thực hiện

- Chỉ thực hiện kết nối, đăng nhập và các truy vấn GET.
- Không gọi API approve/confirm.
- Không tạo, sửa hoặc xóa dữ liệu.
- Không ghi token, mật khẩu, thông tin account hoặc chi tiết Safe nhạy cảm vào báo cáo.

## 5. Khuyến nghị

- Xác nhận base URL chính xác cho adapter CyberArk.
- Cài đặt CA nội bộ hoặc chứng thư hợp lệ trên máy chạy ứng dụng.
- Bổ sung `API_KEY` bằng kênh quản lý secret an toàn; không ghi secret vào Git.
- Cập nhật `ITSUPPORT_BASE_URL` tới hệ thống thật trước khi bật luồng đánh giá request.
- Kiểm tra log PVWA cho endpoint `Platforms` trả HTTP 500.
- Chỉ kiểm thử các API thay đổi trạng thái sau khi có phê duyệt riêng và có kế hoạch rollback.
