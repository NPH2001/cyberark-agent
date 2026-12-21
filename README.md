# CyberArk AI Approver (backend)

Tự động duyệt request đặc quyền CyberArk; không đạt thì chuyển người có thẩm quyền (fail closed).

Luồng: `eligibility` (Pending, request còn hiệu lực không quá 24 giờ, safe ngoại lệ, thời lượng) → `reason` (lý do cụ thể, ghi đầy đủ mục đích, không viết tắt) →
`change_request` (nếu lý do có CR: CR phải được duyệt và cửa sổ PSM phải nằm trọn trong Scheduled Start/End) → APPROVE / ESCALATE.

## Chạy

    cp .env.example .env   # điền thông tin
    docker login harbor.abbank.vn
    docker compose pull
    docker compose up -d
    docker compose logs -f approver
    curl -X POST "localhost:8000/requests/123/evaluate"                 # dry-run (mặc định)
    # Người duyệt gửi human decision sau khi xem snapshot_fingerprint:
    curl -X POST "localhost:8000/requests/123/human-decision" \
      -H "X-API-Key: $API_KEY" -H "X-Actor: reviewer" \
      -H "Content-Type: application/json" \
      -d '{"action":"APPROVE","snapshot_fingerprint":"<64-hex>","comment":"Đã kiểm tra"}'
    # Batch apply is disabled by default; when explicitly enabled it also needs
    # a separate server-side X-Batch-Admin-Key (never expose this to browsers).
    curl -X POST "localhost:8000/requests/process-pending?dry_run=false" \
      -H "X-API-Key: $API_KEY" -H "X-Batch-Admin-Key: $BATCH_APPLY_ADMIN_API_KEY"
    # Nếu Confirm timeout/5xx, không retry apply; đối soát thủ công:
    curl -X POST "localhost:8000/requests/123/reconcile" -H "X-API-Key: $API_KEY"

## Quy chuẩn phát triển

Quy chuẩn SOLID, DRY, KISS và YAGNI đã được đưa vào repository:

- `AGENT.md`: quy định bắt buộc cho agent và người phát triển.
- `docs/CODE_REVIEW_STANDARD.md`: checklist và tiêu chí review chi tiết.
- `.pre-commit-config.yaml`: quality gates trước khi commit.
- `pyproject.toml`: cấu hình lint/format/test.

Cài quality gates local:

    pip install -r requirements-dev.txt
    pip install pre-commit ruff
    pre-commit install

## Test

    pip install -r requirements-dev.txt && pytest

## Lưu ý
- Khi bật `CYBERARK_VERIFY_TLS=true`, `CYBERARK_BASE_URL` phải dùng hostname có trong chứng thư TLS (ví dụ `https://pas2.abbank.vn`). `CYBERARK_HOST_HEADER` chỉ hỗ trợ định tuyến virtual host, không thay đổi TLS SNI; không dùng URL IP trừ khi chứng thư có IP SAN hoặc đã có cơ chế transport phù hợp.
- Adapter ITSupport hỗ trợ response JSON có envelope và cấu hình endpoint/header qua `ITSUPPORT_CHANGE_PATH`, `ITSUPPORT_AUTH_HEADER`, `ITSUPPORT_AUTH_SCHEME`. Nếu `ITSUPPORT_BASE_URL` đã có `/api`, không lặp `api/` trong path (adapter tự chuẩn hóa trường hợp này). Cần điền đúng contract API thật trước khi bật approve.
- Phân tích policy vẫn dùng luật xác định (`app/checks/`); AI chỉ giải thích request đạt/sai ở từng check, không được thay đổi kết quả `APPROVE/ESCALATE`.
- AI review mặc định tắt (`AI_REVIEW_ENABLED=false`); chỉ bật sau khi gateway được phê duyệt về phân loại dữ liệu. Endpoint phải là HTTPS và host nằm trong `AI_REVIEW_TRUSTED_HOSTS`; lỗi hoặc timeout AI không làm request được approve.
- `X-Actor` chỉ là nhãn chưa xác thực (`unverified:*`), không phải bằng chứng danh tính; production cần tích hợp identity provider/JWT hoặc mTLS. Human decision hiện chỉ là lớp audit cục bộ cho REJECT vì repository chưa có contract Reject/Cancel của CyberArk.
- Audit dùng lock liên process và ghi bền vững trước/sau side effect; nếu audit hỏng hoặc bị corrupt, hệ thống từ chối tiếp tục approve.
- Response `/requests/{id}/review`, `/requests/{id}/evaluate` và process-pending có trường `ai_review` gồm `summary`, `verdict`, `recommendation` và đánh giá từng check.
- Tab dữ liệu lý do dùng các endpoint `/api/security/reason-knowledge` (root service vẫn giữ alias `/reason-knowledge`): admin có thể thêm/sửa/tắt lý do chuẩn; chỉ record `enabled=true` được đưa vào prompt mỗi lần AI review. Dữ liệu chỉ là tham khảo, không thay thế policy engine và không tự thay đổi `APPROVE/ESCALATE`. Bản ghi được lưu trong SQLite tại `REASON_KNOWLEDGE_PATH`, cập nhật có audit riêng tại `REASON_KNOWLEDGE_AUDIT_PATH`; mutation production yêu cầu `X-Reason-Admin-Key` tương ứng `REASON_KNOWLEDGE_ADMIN_API_KEY`. Feedback `incorrect` phải có category thực tế hoặc comment; nullable fields dùng `null`.
- Batch apply (`POST /requests/process-pending?dry_run=false`) mặc định bị tắt bởi `BATCH_APPLY_ENABLED=false`; khi bật phải dùng credential riêng `BATCH_APPLY_ADMIN_API_KEY` qua header server-side `X-Batch-Admin-Key`. Batch dry-run vẫn dùng `dry_run=true`; không đưa batch-admin key xuống browser.
- Audit log JSONL production nằm ở `data/audit.jsonl` trên host và được mount vào `/data/audit.jsonl`; trước khi chạy compose cần bảo đảm thư mục `data/` writable bởi UID/GID của user chạy container (hoặc dùng named volume). Simulation dùng named volume riêng; xem [docs/SIMULATION.md](docs/SIMULATION.md) để reset volume.
