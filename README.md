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
    # Đánh giá thử mọi request pending (dry_run=false đã gỡ: trả 410, không có duyệt hàng loạt):
    curl -X POST "localhost:8000/requests/process-pending" -H "X-API-Key: $API_KEY"
    # Nếu Confirm timeout/5xx, không retry apply; đối soát thủ công:
    curl -X POST "localhost:8000/requests/123/reconcile" -H "X-API-Key: $API_KEY"

## Tự động quét và đánh giá (Auto review)

Worker nền quét request pending và đánh giá thử (policy + AI Review), không bao giờ duyệt hay từ chối; bật/tắt qua `PUT /auto-review/enabled`. Chi tiết luồng, API và cấu hình: [docs/AUTO_REVIEW.md](docs/AUTO_REVIEW.md).
## Chạy cùng ITSM Agent (giao diện, chỉ dùng fake)

Cần checkout `itsm-agent` nằm cạnh repo này (hoặc đặt `ITSM_AGENT_REPO`):

    docker compose -f docker-compose.integration.yml up --build
    # Kiểm tra từng chặng kết nối (chạy lại bất cứ lúc nào):
    docker compose -f docker-compose.integration.yml run --rm connection-check

Mở http://localhost:8080, đăng nhập `admin` / `Admin@123456` (đổi bằng `ITSM_ADMIN_USER`, `ITSM_ADMIN_PASSWORD`), vào tab "Duyệt truy cập đặc quyền". Compose này build approver từ `python:3.11-slim` (đặt `PYTHON_IMAGE` để dùng image harbor như production); `docker build` trực tiếp vẫn mặc định dùng image harbor, đổi bằng `--build-arg PYTHON_IMAGE=python:3.11-slim` khi không vào được harbor. Reset: `down -v`.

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
    ruff check app tests simulator

Kiểm thử trình duyệt xuyên suốt (Browser → ITSM frontend → BFF → agent → fake PVWA/ITSupport) và benchmark: xem [e2e/README.md](e2e/README.md). Bộ này không nằm trong `pytest` mặc định.

## Lưu ý
- BFF đọc `GET /capabilities` bằng API key server-side. `batch_apply_enabled` luôn là `false` (duyệt hàng loạt đã gỡ; trường giữ lại cho BFF cũ). `reason_knowledge_enabled` chỉ bật khi thao tác ghi Dữ liệu lý do sẽ được chấp nhận với `X-Reason-Admin-Key` mà BFF gửi (production: `REASON_KNOWLEDGE_ADMIN_API_KEY` an toàn và khớp; simulation không cấu hình khóa thì luôn bật). BFF vẫn kiểm tra quyền của người dùng và cấu hình riêng trước mỗi thao tác.
- `/capabilities` còn trả `reject_enabled` (theo `CYBERARK_REJECT_ENABLED`: từ chối có gọi Reject trên CyberArk hay chỉ ghi nhật ký nội bộ) và `ai_review_feedback_enabled` (kho feedback SQLite `AI_REVIEW_FEEDBACK_PATH` dùng được). Contract Reject xem `docs/CYBERARK_API_ENDPOINTS.md` mục 3.5, cần xác minh trên PVWA thật trước khi bật.
- Feedback AI Review: `POST /requests/{id}/ai-review-feedback` (`snapshot_fingerprint`, `ai_verdict`, `feedback=correct|incorrect`, `comment` bắt buộc khi `incorrect`; trùng người + snapshot → 409) và `GET /ai-review-feedback?request_id=&limit=&offset=`. Dữ liệu chỉ để tinh chỉnh AI, policy không đọc.
- Khi bật `CYBERARK_VERIFY_TLS=true`, `CYBERARK_BASE_URL` phải dùng hostname có trong chứng thư TLS (ví dụ `https://pas2.abbank.vn`). `CYBERARK_HOST_HEADER` chỉ hỗ trợ định tuyến virtual host, không thay đổi TLS SNI; không dùng URL IP trừ khi chứng thư có IP SAN hoặc đã có cơ chế transport phù hợp.
- Adapter ITSupport hỗ trợ response JSON có envelope và cấu hình endpoint/header qua `ITSUPPORT_CHANGE_PATH`, `ITSUPPORT_AUTH_HEADER`, `ITSUPPORT_AUTH_SCHEME`. Nếu `ITSUPPORT_BASE_URL` đã có `/api`, không lặp `api/` trong path (adapter tự chuẩn hóa trường hợp này). Cần điền đúng contract API thật trước khi bật approve.
- Phân tích policy vẫn dùng luật xác định (`app/checks/`); AI chỉ giải thích request đạt/sai ở từng check, không được thay đổi kết quả `APPROVE/ESCALATE`.
- AI review mặc định tắt (`AI_REVIEW_ENABLED=false`); chỉ bật sau khi gateway được phê duyệt về phân loại dữ liệu. Endpoint phải là HTTPS và host nằm trong `AI_REVIEW_TRUSTED_HOSTS`; lỗi hoặc timeout AI không làm request được approve.
- `X-Actor` chỉ là nhãn chưa xác thực (`unverified:*`), không phải bằng chứng danh tính; production cần tích hợp identity provider/JWT hoặc mTLS. REJECT chỉ ghi audit cục bộ, trừ khi bật `CYBERARK_REJECT_ENABLED` (khi đó gọi Reject trên CyberArk).
- Audit dùng lock liên process và ghi bền vững trước/sau side effect; nếu audit hỏng hoặc bị corrupt, hệ thống từ chối tiếp tục approve.
- Response `/requests/{id}/review`, `/requests/{id}/evaluate` và process-pending có trường `ai_review` gồm `summary`, `verdict`, `recommendation` và đánh giá từng check.
- Tab dữ liệu lý do dùng các endpoint `/api/security/reason-knowledge` (root service vẫn giữ alias `/reason-knowledge`): admin có thể thêm/sửa/tắt lý do chuẩn; chỉ record `enabled=true` được đưa vào prompt mỗi lần AI review. Dữ liệu chỉ là tham khảo, không thay thế policy engine và không tự thay đổi `APPROVE/ESCALATE`. Bản ghi được lưu trong SQLite tại `REASON_KNOWLEDGE_PATH`, cập nhật có audit riêng tại `REASON_KNOWLEDGE_AUDIT_PATH`; mutation production yêu cầu `X-Reason-Admin-Key` tương ứng `REASON_KNOWLEDGE_ADMIN_API_KEY`. Feedback `incorrect` phải có category thực tế hoặc comment; nullable fields dùng `null`.
- Duyệt thật chỉ qua `POST /requests/{id}/human-decision` kèm `snapshot_fingerprint`, từng request một. `evaluate?dry_run=false` và `process-pending?dry_run=false` đã gỡ (trả `410 Gone`); `BATCH_APPLY_ENABLED`, `BATCH_APPLY_ADMIN_API_KEY` và header `X-Batch-Admin-Key` không còn tác dụng, có thể xóa khỏi cấu hình.
- Audit log JSONL production nằm ở `data/audit.jsonl` trên host và được mount vào `/data/audit.jsonl`; trước khi chạy compose cần bảo đảm thư mục `data/` writable bởi UID/GID của user chạy container (hoặc dùng named volume). Simulation dùng named volume riêng; xem [docs/SIMULATION.md](docs/SIMULATION.md) để reset volume.
