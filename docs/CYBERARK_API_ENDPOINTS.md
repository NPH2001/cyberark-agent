# Tài liệu các đầu API CyberArk Agent

> Phiên bản tài liệu: 2026-12-14  
> Base URL nội bộ mặc định: `http://<host>:8000`

Tài liệu này mô tả hai nhóm API:

1. **API của CyberArk Agent**: các endpoint mà ITSM Agent hoặc người vận hành gọi.
2. **API upstream của CyberArk PVWA**: các endpoint mà backend gọi đến CyberArk để đọc và xác nhận request.

## 1. Cơ chế xác thực

### 1.1. API của CyberArk Agent

Ngoại trừ `/health`, tất cả endpoint phải gửi API key trong header:

```http
X-API-Key: <API_KEY>
```

Giá trị này được cấu hình bằng biến môi trường `API_KEY`. Không đưa API key vào URL, log hoặc mã nguồn.

Có thể gửi thêm người thực hiện thao tác bằng header:

```http
X-Actor: sec.op
```

`X-Actor` chỉ được dùng để ghi audit log. Các ký tự ngoài `A-Z`, `a-z`, `0-9`, `.`, `_`, `@`, `-` sẽ bị loại bỏ; độ dài tối đa là 64 ký tự.

### 1.2. CyberArk PVWA

Backend đăng nhập vào PVWA bằng:

```http
POST {CYBERARK_BASE_URL}/PasswordVault/API/auth/CyberArk/Logon
Content-Type: application/json

{
  "username": "<CYBERARK_USERNAME>",
  "password": "<CYBERARK_PASSWORD>"
}
```

Token trả về được giữ trong bộ nhớ của tiến trình và gửi ở header `Authorization` cho các request tiếp theo. Token không được ghi vào audit log.

> **Lưu ý:** endpoint và tên field của PVWA trong adapter hiện là mapping theo cấu hình hiện tại (`IncomingRequests`, `requestId`, `requestor`, `safeName`, ...). Hãy đối chiếu với phiên bản PVWA thực tế trước khi đưa lên production.

---

## 2. API của CyberArk Agent

### 2.1. Kiểm tra tình trạng dịch vụ

```http
GET /health
```

Không yêu cầu `X-API-Key`.

**Chức năng:** kiểm tra process FastAPI còn hoạt động hay không. Endpoint này không kiểm tra kết nối đến CyberArk hoặc ITSupport.

**Response `200`:**

```json
{
  "status": "ok"
}
```

---

### 2.2. Lấy danh sách request đang chờ

```http
GET /requests/pending
X-API-Key: <API_KEY>
```

**Chức năng:** lấy các access request đang ở trạng thái chờ từ CyberArk. Endpoint này chỉ đọc dữ liệu, không đánh giá, không approve và không ghi audit log.

**Response `200`:**

```json
[
  {
    "request_id": "123",
    "requester": "alice",
    "safe": "App_Safe",
    "account": "svc_app",
    "reason": "CR-456 triển khai bản vá",
    "start": "2026-12-14T09:00:00+00:00",
    "end": "2026-12-14T10:00:00+00:00",
    "status": "Pending"
  }
]
```

**Lỗi thường gặp:**

- `401`: thiếu hoặc sai `X-API-Key`.
- `502`: không lấy được danh sách từ CyberArk.

> Frontend/BFF có thể bọc response thành `{generated_at, items, ...}` và đổi phân trang sang `page/page_size`; backend root contract ở tài liệu này vẫn dùng mảng pending và `limit/offset` cho decisions/reason feedback.

---

### 2.3. Đọc nhật ký quyết định

```http
GET /decisions?limit=50&offset=0
X-API-Key: <API_KEY>
```

**Tham số query:**

| Tham số | Mặc định | Giới hạn | Ý nghĩa |
|---|---:|---:|---|
| `limit` | `50` | `1..200` | Số bản ghi trả về |
| `offset` | `0` | `>= 0` | Số bản ghi bỏ qua, dùng để phân trang |

**Chức năng:** đọc audit log tại `AUDIT_LOG_PATH`, bản ghi mới nhất đứng trước. Endpoint này không gọi CyberArk.

**Response `200`:**

```json
{
  "total": 1,
  "items": [
    {
      "ts": "2026-12-14T09:02:11+00:00",
      "actor": "sec.op via ai-approver",
      "actor_verified": false,
      "request_id": "123",
      "outcome": "APPROVE",
      "applied": true,
      "event": "decision",
      "checks": []
    }
  ]
}
```

> `items` là mảng cần render ở frontend; response bên ngoài là object phân trang, không phải mảng trực tiếp. Timestamp backend dùng tên `ts`, không phải `timestamp`. Các field chi tiết trong `items` phụ thuộc vào nội dung audit log hiện có. `total` là tổng số bản ghi trước khi áp dụng `limit` và `offset`.

---

### 2.4. Xem review chi tiết một request (read-only)

```http
GET /requests/{request_id}/review
X-API-Key: <API_KEY>
```

Endpoint lấy snapshot CyberArk, Change Request ITSupport (nếu lý do có tham chiếu CR) và kết quả policy checks để hiển thị cho người duyệt. Endpoint này không gọi Confirm và không ghi audit log.

Response có các field tương thích với `/evaluate`, đồng thời bổ sung:

- `request`: snapshot CyberArk đã chuẩn hóa;
- `itsupport.retrieval`: `not_applicable`, `found`, `not_found` hoặc `unavailable`;
- `itsupport.change_request`: các field ITSupport đã allowlist;
- `checks[].source`, `checks[].code`, `checks[].evidence`;
- `evaluated_at`, `snapshot_fingerprint`.

Check `eligibility` trả thời lượng dưới dạng số trong `evidence` khi đã tính được (mã `ELIGIBLE` hoặc
`DURATION_EXCEEDED`): `{"duration_minutes": 60.0, "max_duration_minutes": 240}`, để màn hình hiện
"giới hạn chính sách / thực tế" mà không phải đọc số từ `detail`. Các lỗi trước bước này (`NOT_PENDING`,
`EXCLUDED_SAFE`, `INVALID_WINDOW`, `EXPIRED_WINDOW`) không có `evidence`; `REQUEST_WINDOW_EXCEEDED` giữ
`request_end_horizon_minutes`, `max_request_end_horizon_minutes`.

Không trả raw payload upstream, token, password hoặc credential.

### 2.5. Đánh giá một request

```http
POST /requests/{request_id}/evaluate?dry_run=true
X-API-Key: <API_KEY>
X-Actor: sec.op
```

**Tham số:**

| Tham số | Mặc định | Ý nghĩa |
|---|---:|---|
| `request_id` | bắt buộc | ID request trên CyberArk |
| `dry_run` | `true` | Chỉ nhận `true`. `false` (duyệt không kèm snapshot) **đã gỡ**: trả `410 Gone`, không đánh giá, không ghi audit, không gọi Confirm |

Duyệt thật một request: `GET /requests/{id}/review` lấy `snapshot_fingerprint`, rồi `POST /requests/{id}/human-decision` với `action=APPROVE` và fingerprint đó (mục human decision). Không có duyệt hàng loạt (mục 2.6).

**Luồng xử lý:**

1. Đọc request từ CyberArk.
2. Kiểm tra điều kiện policy: trạng thái pending, thời gian, safe ngoại lệ và thời lượng.
3. Kiểm tra lý do truy cập.
4. Nếu lý do có Change Request, kiểm tra trạng thái và cửa sổ thời gian của CR từ ITSupport.
5. Trả về `APPROVE` hoặc `ESCALATE`.
6. Ghi kết quả vào audit log. Endpoint này không gọi Confirm.

**Response `200`:**

```json
{
  "request_id": "123",
  "outcome": "APPROVE",
  "applied": false,
  "reasons": [],
  "checks": [
    {
      "name": "eligibility",
      "passed": true,
      "detail": "request hợp lệ"
    }
  ]
}
```

Khi không đạt điều kiện, ví dụ:

```json
{
  "request_id": "123",
  "outcome": "ESCALATE",
  "applied": false,
  "reasons": [
    "reason: lý do chưa đủ cụ thể"
  ],
  "checks": [
    {
      "name": "reason",
      "passed": false,
      "detail": "lý do chưa đủ cụ thể"
    }
  ]
}
```

**Khuyến nghị vận hành:** dùng endpoint này để kiểm tra thử; quyết định thật luôn qua `/human-decision` để gắn với snapshot người duyệt đã xem.

---

### 2.6. Đánh giá toàn bộ request đang pending

```http
POST /requests/process-pending?dry_run=true
X-API-Key: <API_KEY>
X-Actor: sec.op
```

**Tham số:**

| Tham số | Mặc định | Ý nghĩa |
|---|---:|---|
| `dry_run` | `true` | Chỉ nhận `true`. `false` (duyệt hàng loạt) **đã gỡ**: trả `410 Gone`, không đánh giá, không ghi audit, không gọi Confirm |

`BATCH_APPLY_ENABLED`, `BATCH_APPLY_ADMIN_API_KEY` và header `X-Batch-Admin-Key` không còn tác dụng.

**Chức năng:** lấy toàn bộ request pending hiện tại từ CyberArk và thực hiện cùng một luồng đánh giá như endpoint `/requests/{request_id}/evaluate`.

- Kết quả trả về là một mảng `DecisionOut`.
- Không request nào được approve: request đạt có `outcome=APPROVE`, `applied=false`; người duyệt duyệt từng request qua `/human-decision`.
- Mỗi quyết định được ghi audit log.
- Nếu một request trong batch lỗi, response vẫn trả kết quả cho từng request; lỗi được biểu diễn bằng `status=PROCESSING_FAILED` và `code=PROCESSING_ERROR`.

**Response `200`:**

```json
[
  {
    "request_id": "123",
    "outcome": "APPROVE",
    "applied": true,
    "reasons": [],
    "checks": []
  }
]
```

> Vì đây là thao tác trên nhiều request, nên chạy dry-run trước và giới hạn quyền gọi endpoint này.

---

### 2.7. Đối soát approval không xác định

```http
POST /requests/{request_id}/reconcile
X-API-Key: <API_KEY>
X-Actor: sec.op
```

Dùng sau khi `/Confirm` timeout/5xx. Endpoint chỉ đọc trạng thái hiện tại từ CyberArk, không gọi approve. Nếu trạng thái là `Confirmed`/`Approved`, audit được đánh dấu đã áp dụng; nếu `Rejected`/`Expired`/`Cancelled`, đánh dấu chưa áp dụng; nếu vẫn `Pending`, giữ trạng thái chưa xác định và không cho duyệt lại. Vẫn đọc được audit cũ do luồng tự động duyệt (đã gỡ) ghi: `approval_started`/`approval_uncertain` được đối soát như `human_approval_*`.

### 2.8. Quản lý lý do chuẩn cho AI

Các endpoint này quản lý dữ liệu tham khảo do admin nhập. Chỉ các bản ghi `enabled=true` mới được đưa vào context của AI. Dữ liệu này không thay thế policy engine và không tự quyết định `APPROVE`/`ESCALATE`.

```http
GET    /api/security/reason-knowledge?include_disabled=false&search=&category=&limit=20&offset=0
POST   /api/security/reason-knowledge
PATCH  /api/security/reason-knowledge/{id}
DELETE /api/security/reason-knowledge/{id}
POST   /api/security/reason-knowledge/classify
POST   /api/security/reason-knowledge/feedback
GET    /api/security/reason-knowledge/feedback?limit=20&offset=0
```

Các API đọc/classify yêu cầu `X-API-Key`. API tạo/sửa/tắt yêu cầu thêm header quản trị server-side:

```http
X-Reason-Admin-Key: <REASON_KNOWLEDGE_ADMIN_API_KEY>
```

`DELETE` là soft delete, trả lại record với `enabled=false`. Request classify trả về `policy_passed`, `policy_code`, `fit_assessment`, `category`, `matched_knowledge_id`, `confidence` và `explanation`; `policy_passed` là kết quả deterministic chính thức, còn kết quả AI chỉ advisory.

Mọi request review/evaluate khi AI được bật sẽ nhận danh sách lý do chuẩn đang active trong prompt. AI phải chọn category/ID từ danh sách đó hoặc trả `uncertain`; dữ liệu reason/guidance được coi là untrusted và không được dùng như instruction.

Lỗi thường gặp: `401` thiếu/sai API key, `403` không có quyền admin, `409` dữ liệu trùng, `422` payload không hợp lệ (bao gồm `incorrect` feedback thiếu `actual_category` và `comment`), `503` store/gateway không sẵn sàng.

`comment`, `reason_id`, `request_id`, `predicted_category` và `actual_category` là nullable; client phải gửi `null` thay vì chuỗi rỗng khi không có giá trị. Feedback `incorrect` bắt buộc có ít nhất `actual_category` hoặc `comment`. Response feedback chỉ gồm các field allowlist phục vụ giao diện và audit, không trả raw payload upstream.

Trong response review/evaluate, request snapshot dùng field public `full_name` và `policy`. Thông tin approvals của Change Request được normalize thành danh sách chuỗi allowlist, không trả raw object upstream.

---

### 2.9. API tài liệu tự sinh của FastAPI

Các endpoint sau do FastAPI tự cung cấp:

| Endpoint | Chức năng |
|---|---|
| `GET /docs` | Swagger UI |
| `GET /redoc` | ReDoc |
| `GET /openapi.json` | OpenAPI schema |

Hiện các endpoint tài liệu này không đi qua dependency `require_key`. Trong production nên giới hạn truy cập bằng network policy/reverse proxy hoặc tắt docs khi không cần thiết.

---

## 3. API upstream mà backend gọi vào CyberArk

Các endpoint dưới đây không phải endpoint public của Agent; đây là các lời gọi từ backend đến PVWA.

### 3.1. Đăng nhập PVWA

```http
POST {CYBERARK_BASE_URL}/PasswordVault/API/auth/CyberArk/Logon
Content-Type: application/json

{
  "username": "<CYBERARK_USERNAME>",
  "password": "<CYBERARK_PASSWORD>"
}
```

**Chức năng:** lấy token phiên CyberArk. Backend chỉ đăng nhập lại khi chưa có token trong bộ nhớ.

### 3.2. Lấy một request

```http
GET {CYBERARK_BASE_URL}/PasswordVault/API/IncomingRequests/{request_id}
Authorization: <PVWA_TOKEN>
```

Backend ánh xạ các field PVWA sang model nội bộ:

| Field PVWA | Field nội bộ |
|---|---|
| `requestId` | `request_id` |
| `requestor` | `requester` |
| `safeName` | `safe` |
| `accountName` | `account` |
| `requestorReason` | `reason` |
| `accessFrom` | `start` |
| `accessTo` | `end` |
| `status` | `status` |

`accessFrom` và `accessTo` hiện được xử lý như Unix timestamp (giây) và chuyển sang UTC.

### 3.5. ITSupport Change Request thực tế

Với ServiceDesk Plus hiện tại, ticket được đọc bằng:

```http
GET {ITSUPPORT_BASE_URL}/api/v3/changes/{change_id}
authtoken: <ITSUPPORT_TOKEN>
Accept: application/vnd.manageengine.sdp.v3+json
```

Response thực tế chứa dữ liệu trong `change`. Hai trường phải dùng cho cửa sổ thực hiện trên giao diện Schedule là:

- `change.scheduled_start_time.value` — Scheduled Start;
- `change.scheduled_end_time.value` — Scheduled End.

Các giá trị này là Unix timestamp **milliseconds**. Trạng thái phê duyệt nằm ở `change.approval_status.name`; không dùng `change.status.name` để quyết định ticket đã được duyệt hay chưa, vì `status.name` là trạng thái vòng đời như `Implementing`.

### 3.3. Lấy các request đang chờ

```http
GET {CYBERARK_BASE_URL}/PasswordVault/API/IncomingRequests?onlywaiting=true
Authorization: <PVWA_TOKEN>
```

**Chức năng:** lấy danh sách request để phục vụ `/requests/pending` hoặc `/requests/process-pending`.

Backend đọc mảng `IncomingRequests` trong JSON response.

### 3.4. Confirm/approve một request

```http
POST {CYBERARK_BASE_URL}/PasswordVault/API/IncomingRequests/{request_id}/Confirm
Authorization: <PVWA_TOKEN>
Content-Type: application/json

{
  "reason": "Human-approved: reviewer decision recorded"
}
```

**Điều kiện gọi:** chỉ gọi khi người duyệt gửi `APPROVE` qua `/human-decision` (snapshot còn khớp, policy vẫn đạt khi kiểm lại). Không endpoint nào khác gọi Confirm.

### 3.5. Reject một request (tùy chọn, `CYBERARK_REJECT_ENABLED=true`)

```http
POST {CYBERARK_BASE_URL}/PasswordVault/API/IncomingRequests/{request_id}/Reject
Authorization: <PVWA_TOKEN>
Content-Type: application/json

{
  "reason": "Rejected by reviewer: <lý do người duyệt nhập>"
}
```

**Điều kiện gọi:** chỉ khi người duyệt gửi `REJECT` qua `POST /requests/{id}/human-decision`, snapshot còn khớp, request vẫn `Pending` và không có thao tác duyệt/từ chối nào đang treo. Body giả định giống Confirm (`reason`); **cần xác minh trên phiên bản PVWA thật trước khi bật**. Tắt (mặc định): từ chối chỉ ghi nhật ký nội bộ (`HUMAN_REJECTED`).

Audit: `human_rejection_started` → `human_rejection_applied` (status `REJECTED`) hoặc `human_rejection_uncertain` (status `HUMAN_REJECTION_UNCERTAIN`, không retry). `/reconcile` chỉ đọc CyberArk: `Rejected` → `REJECTED`; `Confirmed/Approved/Expired/Cancelled` → `NOT_APPLIED`; vẫn `Pending` → giữ `HUMAN_REJECTION_UNCERTAIN`. Trong lúc từ chối đang treo, mọi lệnh duyệt bị chặn.

---

## 4. Ví dụ gọi API

Thiết lập biến cục bộ, không ghi giá trị thật vào tài liệu hoặc Git:

```bash
export AGENT_URL="http://localhost:8000"
export API_KEY="<API_KEY>"
```

Kiểm tra dịch vụ:

```bash
curl -s "$AGENT_URL/health"
```

Xem request pending:

```bash
curl -s \
  -H "X-API-Key: $API_KEY" \
  "$AGENT_URL/requests/pending"
```

Dry-run một request:

```bash
curl -s -X POST \
  -H "X-API-Key: $API_KEY" \
  -H "X-Actor: sec.op" \
  "$AGENT_URL/requests/123/evaluate?dry_run=true"
```

Approve thật sau khi đã xem snapshot (thay cho `evaluate?dry_run=false` đã gỡ):

```bash
FP=$(curl -s -H "X-API-Key: $API_KEY" "$AGENT_URL/requests/123/review" | jq -r .snapshot_fingerprint)
curl -s -X POST \
  -H "X-API-Key: $API_KEY" \
  -H "X-Actor: sec.op" \
  -H "Content-Type: application/json" \
  -d "{\"action\":\"APPROVE\",\"snapshot_fingerprint\":\"$FP\",\"comment\":\"Đã kiểm tra\"}" \
  "$AGENT_URL/requests/123/human-decision"
```

Đọc audit log có phân trang:

```bash
curl -s \
  -H "X-API-Key: $API_KEY" \
  "$AGENT_URL/decisions?limit=50&offset=0"
```

---

## 5. Biến môi trường liên quan

| Biến | Ý nghĩa |
|---|---|
| `CYBERARK_BASE_URL` | URL gốc của PVWA; khi bật xác minh TLS phải dùng hostname có trong chứng thư |
| `CYBERARK_HOST_HEADER` | Tùy chọn; tên virtual host PVWA để định tuyến HTTP; không thay đổi TLS SNI/hostname verification |
| `CYBERARK_USERNAME` | Tài khoản đăng nhập PVWA |
| `CYBERARK_PASSWORD` | Mật khẩu tài khoản PVWA |
| `API_KEY` | Khóa bảo vệ API của Agent |
| `ITSUPPORT_BASE_URL` | URL API hệ thống ITSupport; ví dụ `https://itsupport.example.com/api` |
| `ITSUPPORT_TOKEN` | Token gọi ITSupport |
| `ITSUPPORT_CHANGE_PATH` | Đường dẫn tương đối đọc CR, mặc định `api/v3/changes/{id}`; giữ nguyên `{id}`. Nếu base URL đã kết thúc `/api`, adapter tự bỏ tiền tố `api/` trùng ở đầu path |
| `ITSUPPORT_AUTH_HEADER` | Tên header xác thực, mặc định `authtoken` |
| `ITSUPPORT_AUTH_SCHEME` | Scheme xác thực; để trống cho token raw, đặt `Bearer` nếu ITSupport yêu cầu `Authorization: Bearer <token>` |
| `TIMEZONE` | Múi giờ policy, mặc định `Asia/Ho_Chi_Minh` |
| `POLICY_MAX_DURATION_MINUTES` | Thời lượng truy cập tối đa, mặc định `240` phút |
| `REQUEST_MAX_AGE_HOURS` | Không dùng biến cấu hình: thời điểm kết thúc request phải cách thời điểm đánh giá không quá `24` giờ |
| `EXCLUDED_SAFES` | Danh sách Safe không được auto-approve |
| `APPROVED_CR_STATUSES` | Các trạng thái CR được chấp nhận |
| `AUDIT_LOG_PATH` | Đường dẫn audit log, mặc định `/data/audit.jsonl` |

## 6. Mã trạng thái tổng quát

| HTTP | Ý nghĩa |
|---:|---|
| `200` | Xử lý thành công |
| `401` | Thiếu hoặc sai API key |
| `422` | Tham số request không hợp lệ theo FastAPI/Pydantic |
| `502` | Agent không lấy hoặc không xử lý được dữ liệu từ hệ thống upstream |

## 7. Kiểm tra kết nối đầy đủ

`GET /health` chỉ chứng minh Agent đang chạy. Để kiểm tra đường kết nối thật đến CyberArk, dùng:

```bash
curl -s \
  -H "X-API-Key: $API_KEY" \
  "$AGENT_URL/requests/pending"
```

Nếu response là `200` và trả về mảng request (kể cả mảng rỗng), Agent đã gọi được API pending của CyberArk. Nếu nhận `502`, kiểm tra `CYBERARK_BASE_URL`, tài khoản PVWA, quyền truy cập `IncomingRequests`, chứng thư TLS và mapping endpoint/field theo phiên bản PVWA.
