# Hướng dẫn chạy mô phỏng CyberArk AI Approver

Môi trường mô phỏng dùng Fake PVWA và Fake ITSupport, không gọi hệ thống thật và không dùng credential thật.

## Khởi động

```bash
docker compose -f docker-compose.simulation.yml up --build
```

Agent chạy tại `http://localhost:8000` và chỉ bind vào localhost; Fake PVWA và Fake ITSupport chỉ được expose trong Docker network. Không expose port simulation ra mạng ngoài.

Audit của simulation được lưu trong named volume `simulation-audit-data`, không nằm trong thư mục host `data-simulation`. Muốn reset cả trạng thái fake và audit, dừng stack rồi xóa volume:

```bash
docker compose -f docker-compose.simulation.yml down -v
docker compose -f docker-compose.simulation.yml up --build
```

## Chạy dry-run request đạt

```bash
curl -s -X POST \
  -H 'X-API-Key: simulation-api-key' \
  -H 'X-Actor: simulator' \
  'http://localhost:8000/requests/req-approve-001/evaluate?dry_run=true'
```

Kết quả phải là `APPROVE`, `applied=false`. Dry-run không được gọi Confirm. Response cũng có `ai_review` để giải thích từng check; nếu chưa cấu hình gateway thì `status` là `disabled`.

## Approve trong môi trường mô phỏng

```bash
curl -s -X POST \
  -H 'X-API-Key: simulation-api-key' \
  -H 'X-Actor: simulator' \
  'http://localhost:8000/requests/req-approve-001/evaluate?dry_run=false'
```

Kiểm tra trạng thái Fake PVWA:

```bash
curl -s http://localhost:8000/decisions -H 'X-API-Key: simulation-api-key'
# hoặc gọi trực tiếp service trong Docker network khi cần debug
```

## Các request mẫu

| Request ID | Kỳ vọng |
|---|---|
| `req-approve-001` | APPROVE khi CR 123456 hợp lệ và thời gian PSM nằm trong Scheduled Start/End |
| `req-vague-001` | ESCALATE vì lý do chung chung |
| `req-excluded-001` | ESCALATE vì Root_Safe bị loại trừ |
| `req-no-cr-001` | APPROVE theo policy reason hiện tại |
| `req-confirmed-001` | ESCALATE vì không còn Pending |

## Điều khiển Fake PVWA

Các endpoint điều khiển chỉ tồn tại trên Fake PVWA:

```bash
# reset state
curl -X POST http://fake-cyberark:8100/sim/reset

# scenario Confirm lỗi
curl -X POST http://fake-cyberark:8100/sim/scenarios/confirm-failure

# lỗi token/auth một lần
curl -X POST http://fake-cyberark:8100/sim/scenarios/token-expired-once

# bật lỗi timeout khi đọc request
curl -X POST http://fake-cyberark:8100/sim/faults \
  -H 'Content-Type: application/json' \
  -d '{"operation":"get","mode":"timeout"}'
```

## Test tự động

Test adapter dùng ASGI transport, không cần chạy Docker:

```bash
pip install -r requirements-dev.txt
pytest -q
```

## Lưu ý an toàn

- `.env.simulation` chỉ chứa credential giả và đã được ignore.
- `.env.simulation` có `ENVIRONMENT=simulation`; chỉ dùng với các host allowlist của simulator và API key giả cố định.
- Không trỏ `CYBERARK_BASE_URL` hoặc `ITSUPPORT_BASE_URL` của simulation tới hệ thống thật; ứng dụng sẽ từ chối host ngoài allowlist.
- Nếu Confirm timeout/5xx, request chuyển `APPROVAL_UNCERTAIN` và không được retry tự động. Đối soát bằng `POST /requests/{id}/reconcile` sau khi xác nhận trạng thái trên Fake PVWA.
- Không expose các endpoint `/sim/*` trong production.
- Môi trường này chỉ kiểm tra integration flow; chưa thay thế contract test với PVWA sandbox thật.
