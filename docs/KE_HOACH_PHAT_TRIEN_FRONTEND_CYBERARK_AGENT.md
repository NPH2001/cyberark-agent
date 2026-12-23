# Kế hoạch phát triển Frontend cho CyberArk AI Approver

> Cập nhật 22/12/2026: `POST /requests/{id}/evaluate?dry_run=false` ở root và `POST /api/security/requests/{id}/approve` ở BFF đã gỡ. Các bước "gọi `dry_run=false`" trong kế hoạch này được thay bằng `GET …/review` + `POST …/human-decision` kèm `snapshot_fingerprint`. Batch apply (`process-pending?dry_run=false`, nút "Duyệt thật tất cả") cũng đã gỡ ở root, BFF và frontend: các mục batch apply bên dưới không còn áp dụng, chỉ giữ batch dry-run.

- **Phiên bản:** 0.3
- **Ngày cập nhật:** 2026-12-18
- **Phạm vi:** Frontend tích hợp vào hệ thống frontend hiện hữu
- **Thay đổi chính:** Bổ sung contract và hướng dẫn mapping chính xác cho màn hình Decision/Audit History (`items`, `total`, `ts`, `APPROVE`, `applied`), tab Dữ liệu lý do/Phân loại AI và yêu cầu bắt buộc đồng bộ tài liệu sau mọi thay đổi code.
- **Backend liên quan:** CyberArk AI Approver (FastAPI)
- **Đối tượng đọc:** Product owner, frontend engineer, backend engineer, QA, security reviewer và người vận hành ITSM

---

## 1. Mục tiêu và bối cảnh

Backend này cung cấp lớp đánh giá và phê duyệt access request đặc quyền từ CyberArk. Frontend sẽ được xây dựng như một module trong hệ thống frontend đã có sẵn, không phải một ứng dụng độc lập.

Mục tiêu của frontend:

1. Hiển thị các access request CyberArk đang ở trạng thái chờ.
2. Cho phép người vận hành xem đầy đủ thông tin và kết quả từng policy check.
3. Tách biệt rõ thao tác **đánh giá thử (dry-run)** với thao tác **áp dụng approve thật**.
4. Không cho phép người dùng vô tình approve một request khi backend trả về `ESCALATE` hoặc khi kết quả chưa được xác nhận.
5. Hiển thị audit history và hỗ trợ truy vết: request nào, ai thao tác, kết quả gì, vì sao.
6. Xử lý an toàn các tình huống race condition, lỗi upstream, request đã được người khác xử lý và lỗi xác nhận trên CyberArk.
7. Không làm lộ API key, credential CyberArk, token ITSupport hoặc dữ liệu nhạy cảm lên browser/log phía client.

### 1.1. Nguyên tắc sản phẩm

- **Fail closed:** nếu backend không thể đánh giá chắc chắn, frontend phải hiển thị trạng thái cần xử lý thủ công; không coi lỗi hệ thống là kết quả approve.
- **Explainable decision:** hiển thị `outcome`, từng `check`, `reasons` và `status`, không chỉ hiển thị một màu xanh/đỏ.
- **Two-step action:** luôn evaluate bằng `dry_run=true` trước, sau đó mới cho phép người dùng xác nhận approve thật.
- **Không suy diễn trạng thái:** `APPROVE` là kết quả đánh giá; chỉ `applied=true` hoặc `status=APPROVED` mới thể hiện backend đã thực hiện side effect thành công.
- **Không tin dữ liệu từ UI:** quyền và quyết định cuối cùng vẫn thuộc backend; UI chỉ là lớp điều khiển và trình bày.
- **Tương thích hệ thống hiện hữu:** tận dụng cơ chế đăng nhập, phân quyền, routing, design system, notification, logging và monitoring đang có của frontend hiện tại.

---

## 2. Phạm vi và ngoài phạm vi

### 2.1. Trong phạm vi phiên bản đầu

- Màn hình danh sách pending requests.
- Màn hình/side panel chi tiết request.
- Luồng evaluate một request ở chế độ dry-run.
- Dialog xác nhận và thao tác approve thật cho request đạt điều kiện.
- Luồng đánh giá toàn bộ pending ở chế độ dry-run; batch apply chỉ bật nếu có yêu cầu nghiệp vụ và quyền phù hợp.
- Màn hình lịch sử quyết định/audit có phân trang.
- Tab Dữ liệu lý do: quản lý lý do mẫu, phân loại, hướng dẫn, trạng thái bật/tắt, tìm kiếm/phân trang và feedback kết quả AI.
- Phân loại lý do thử: gửi một lý do tự do đến backend để nhận kết quả tham khảo; kết quả này không điều khiển approve.
- Loading, empty state, retry, lỗi 401/422/502, timeout và mất kết nối.
- Polling hoặc refresh thủ công sau thao tác; backend hiện chưa cung cấp websocket.
- Kiểm thử unit, component, integration/contract và end-to-end trên môi trường mô phỏng.

### 2.2. Ngoài phạm vi phiên bản đầu

Các mục sau chưa có API tương ứng trong backend, chỉ đưa vào backlog khi có yêu cầu và hợp đồng API mới:

- Từ chối/escalate thủ công bằng một endpoint riêng.
- Gán người phê duyệt hoặc workflow nhiều cấp.
- Tìm kiếm, lọc, sort server-side cho pending requests.
- Websocket/SSE realtime.
- Sửa access request hoặc change request.
- Quản trị policy, safe ngoại lệ hoặc danh sách trạng thái CR trên frontend.
- Thay thế audit log bằng hệ thống báo cáo riêng.
- Hiển thị credential, token hoặc dữ liệu bí mật của CyberArk.

---

## 3. Hiện trạng backend cần coi là hợp đồng tích hợp

> Đây là hợp đồng theo code backend hiện tại. Trước khi frontend bắt đầu phát triển chính thức, cần chốt lại bằng OpenAPI/contract test vì FastAPI đang tắt các endpoint `/docs`, `/redoc` và `/openapi.json`.

### 3.1. Xác thực và header

Ngoại trừ `GET /health`, các endpoint đều yêu cầu:

```http
X-API-Key: <API_KEY>
```

Có thể gửi thêm:

```http
X-Actor: <operator-id>
```

`X-Actor` chỉ được backend dùng để ghi audit, không phải cơ chế phân quyền. Backend loại bỏ ký tự ngoài `A-Z`, `a-z`, `0-9`, `.`, `_`, `@`, `-` và giới hạn 64 ký tự.

Các thao tác ghi của tab Dữ liệu lý do (`POST/PATCH/DELETE /reason-knowledge`) còn yêu cầu header server-side `X-Reason-Admin-Key`, tương ứng với `REASON_KNOWLEDGE_ADMIN_API_KEY`. Header này chỉ được BFF thêm vào sau khi kiểm tra quyền admin; không gửi xuống browser.

**Yêu cầu bắt buộc cho frontend:**

- Không bundle `X-API-Key` vào JavaScript, local storage, session storage hoặc URL.
- Không ghi API key vào browser console, error tracking, analytics hoặc client-side request log.
- Ưu tiên gọi một BFF/server-side proxy của hệ thống frontend; BFF giữ API key trong secret manager và thêm header khi gọi backend.
- Nếu kiến trúc bắt buộc browser gọi trực tiếp, phải có phê duyệt security riêng, HTTPS, CORS allowlist, cơ chế cấp credential ngắn hạn và không dùng shared key lâu dài.
- `X-Actor` phải lấy từ danh tính đã xác thực của hệ thống hiện hữu, không cho người dùng tùy ý nhập để giả danh.

### 3.2. Các endpoint frontend sử dụng

#### Tab Dữ liệu lý do và phân loại AI

Backend cung cấp một bounded context riêng cho việc quản lý dữ liệu tham khảo. Các API này không tạo quyết định approve và không được frontend dùng để bật nút approve.

##### Danh sách dữ liệu lý do

```http
GET /reason-knowledge?include_disabled=false&search=&category=&limit=50&offset=0
X-API-Key: <API_KEY>
X-Actor: <operator-id>
```

Response là object phân trang:

```json
{
  "total": 2,
  "items": [
    {
      "id": "rk-abc",
      "reason_text": "Restart nginx do timeout port 443",
      "category": "incident",
      "guidance": "Nêu rõ dịch vụ và lỗi",
      "enabled": true,
      "created_at": "2026-12-18T09:00:00+00:00",
      "updated_at": "2026-12-18T09:00:00+00:00"
    }
  ]
}
```

- `include_disabled=false` là mặc định; tab quản trị có thể truyền `true` để hiển thị bản ghi đã tắt.
- `search` tìm trên `reason_text`, `category`, `guidance`.
- `category` lọc chính xác theo category.
- `limit` từ `1..200`, `offset >= 0`.
- Dữ liệu mới nhất theo `updated_at` đứng trước.

##### Thêm, sửa và tắt lý do

```http
POST /reason-knowledge
PATCH /reason-knowledge/{id}
DELETE /reason-knowledge/{id}
```

Body tạo mới:

```json
{
  "reason_text": "Restart nginx do timeout port 443",
  "category": "incident",
  "guidance": "Nêu rõ dịch vụ và lỗi"
}
```

Giới hạn UI phải khớp backend: `reason_text` 10–2000 ký tự, `category` 1–100 ký tự, `guidance` tối đa 2000 ký tự. `DELETE` là soft delete và trả bản ghi với `enabled=false`; không xóa khỏi lịch sử.

- `201`: tạo thành công.
- `409`: lý do đang bật bị trùng theo nội dung + category.
- `404`: không tìm thấy id khi sửa/tắt.
- `422`: body không hợp lệ.
- `503`: kho dữ liệu không khả dụng; giữ nguyên dữ liệu cũ trên UI và cho phép retry.

##### Phân loại lý do thử

```http
POST /reason-knowledge/classify
```

Body:

```json
{
  "reason_text": "Restart nginx do timeout port 443"
}
```

Response:

```json
{
  "status": "completed",
  "policy_passed": true,
  "policy_code": "REASON_SPECIFIC",
  "fit_assessment": "meets_requirements",
  "category": "incident",
  "matched_knowledge_id": "rk-abc",
  "confidence": "high",
  "explanation": "Lý do khớp với mẫu xử lý sự cố timeout",
  "model": "gpt-5.6-luna",
  "error_code": null
}
```

Các giá trị hợp lệ:

- `status`: `completed`, `disabled`, `misconfigured`, `unavailable`.
- `confidence`: `high`, `medium`, `low`, `uncertain`.
- `category` và `matched_knowledge_id` có thể là `null` khi không đủ cơ sở.
- `policy_passed` và `policy_code` là kết quả kiểm tra lý do xác định; `fit_assessment` là kết quả AI tham khảo.

Kết quả endpoint này chỉ là tham khảo cho operator. Frontend không được dùng `category`, `confidence` hoặc `status=completed` để tự quyết định `APPROVE`, `ESCALATE` hay bật nút approve.

##### Feedback phân loại

```http
POST /reason-knowledge/feedback
GET /reason-knowledge/feedback?limit=50&offset=0
```

Body POST:

```json
{
  "reason_text": "Restart nginx do timeout port 443",
  "feedback": "correct",
  "reason_id": "rk-abc",
  "request_id": "req-123",
  "predicted_category": "incident",
  "actual_category": "incident",
  "comment": "Khớp với xử lý sự cố"
}
```

- `feedback` chỉ nhận `correct` hoặc `incorrect`.
- Với `incorrect`, nên bắt operator nhập `actual_category` hoặc comment.
- Feedback là dữ liệu audit/đánh giá, chưa tự động sửa bản ghi hay fine-tune model.
- UI phải hiển thị thông báo rõ rằng thêm lý do chỉ làm thay đổi dữ liệu tham khảo ở các lần gọi AI sau; không phải huấn luyện model tức thời.

##### AI review mở rộng

Trong `ai_review` của các response review/evaluate, frontend có thể nhận thêm:

```json
{
  "reason_classification": {
    "status": "completed",
    "policy_passed": true,
    "policy_code": "REASON_SPECIFIC",
    "fit_assessment": "meets_requirements",
    "category": "incident",
    "matched_knowledge_id": "rk-abc",
    "confidence": "high",
    "explanation": "...",
    "model": "gpt-5.6-luna",
    "error_code": null
  }
}
```

Render phần này như một card giải thích lý do. `checks[].passed`, `outcome` và `applied` vẫn là dữ liệu chính thức.

#### Health check

```http
GET /health
```

Response:

```json
{ "status": "ok" }
```

Endpoint này chỉ chứng minh process FastAPI còn hoạt động; không chứng minh CyberArk hoặc ITSupport đang sẵn sàng. Không dùng nó làm readiness duy nhất.

#### Danh sách request đang chờ

```http
GET /requests/pending
X-API-Key: <API_KEY>
X-Actor: <operator-id>
```

Response là mảng:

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

Đây là endpoint chỉ đọc. Mảng rỗng là trạng thái hợp lệ, không phải lỗi.

#### Đọc audit/decision history

```http
GET /decisions?limit=50&offset=0
X-API-Key: <API_KEY>
```

Response chuẩn từ backend là **một object phân trang**, không phải một array trực tiếp:

```json
{
  "total": 40,
  "items": [
    {
      "ts": "2026-12-17T09:55:13.683772+00:00",
      "actor": "unverified:antt via ai-approver",
      "actor_verified": false,
      "request_id": "Security_8",
      "outcome": "APPROVE",
      "applied": false,
      "event": "decision",
      "checks": [
        {
          "name": "eligibility",
          "passed": true,
          "detail": "đạt",
          "source": "policy",
          "code": "ELIGIBLE",
          "evidence": null
        }
      ]
    }
  ]
}
```

**Mapping bắt buộc ở frontend:**

```ts
type DecisionHistoryItem = {
  ts: string;
  actor: string;
  actor_verified?: boolean;
  request_id: string;
  outcome: "APPROVE" | "ESCALATE" | string;
  applied: boolean;
  event?: string;
  checks: CheckResult[];
};

type DecisionsPage = {
  total: number;
  items: DecisionHistoryItem[];
};

const body: DecisionsPage = await response.json();
setHistory(body.items ?? []);
setTotal(body.total ?? 0);
```

Không dùng các mapping sau vì không đúng contract backend:

```ts
setHistory(body);              // sai: body là object { total, items }
setHistory(body.history);      // sai: không có field history
item.timestamp;                // sai: field đúng là item.ts
item.outcome === "APPROVED";  // sai: outcome đánh giá là "APPROVE"
```

**Ý nghĩa cần hiển thị:**

- `outcome=APPROVE`: đánh giá đạt; **chưa đồng nghĩa** thao tác approve đã thực hiện.
- `outcome=ESCALATE`: có check không đạt hoặc không thể đánh giá chắc chắn.
- `applied=false`: chưa có side effect; bình thường đối với dry-run và các decision chưa apply.
- `applied=true`: backend đã thực hiện approve thành công.
- `actor`: nhãn actor do backend ghi audit; `actor_verified=false` nghĩa là chưa phải bằng chứng danh tính đã xác thực.
- `ts`: timestamp ISO-8601 có timezone; hiển thị theo timezone người dùng, giữ raw value trong chi tiết/tooltip.
- `checks`: danh sách check; không được chỉ hiển thị màu outcome rồi ẩn chi tiết check.

**Phân trang:**

- Request: `limit` từ `1..200`, `offset >= 0`.
- Backend trả bản ghi mới nhất trước.
- Công thức trang: `offset = pageIndex * limit`.
- Tổng số bản ghi dùng `total`, không dùng `items.length` để tính số trang.
- Khi `items=[]` và `total=0`: hiển thị empty state “Chưa có lịch sử duyệt”, không hiển thị lỗi.
- Khi `total>0` nhưng `items=[]`: dữ liệu đã thay đổi hoặc offset không còn hợp lệ; refetch từ trang đầu, không kết luận là không có lịch sử.
- Sau evaluate/apply: refetch `/decisions` từ `offset=0`.

**Nếu BFF thêm metadata** như `generated_at`, `page`, `page_size`, frontend có thể dùng để hiển thị/debug, nhưng vẫn phải đọc dữ liệu từ `items` và `total` theo contract backend. Không đổi tên `ts` thành `timestamp` trừ khi mapper dùng nhất quán ở mọi component.

#### Evaluate một request

```http
POST /requests/{request_id}/evaluate?dry_run=true
X-API-Key: <API_KEY>
X-Actor: <operator-id>
```

Request không cần JSON body. `request_id` phải URL-encode khi đưa vào path.

Response:

```json
{
  "request_id": "123",
  "outcome": "APPROVE",
  "applied": false,
  "status": "EVALUATED",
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

- `dry_run=true`: chỉ đánh giá, không gọi Confirm CyberArk.
- `dry_run=false`: backend chỉ apply khi `outcome=APPROVE`.
- `outcome` hiện gồm `APPROVE` và `ESCALATE`.
- `applied=true` chỉ nên hiển thị là đã approve khi request thực sự được áp dụng.

#### Evaluate toàn bộ pending

```http
POST /requests/process-pending?dry_run=true
X-API-Key: <API_KEY>
X-Actor: <operator-id>
```

Response là mảng `DecisionOut`. Batch apply có side effect trên nhiều request, vì vậy mặc định UI phải chạy dry-run và hiển thị preview trước. Nút apply batch cần feature flag + quyền riêng; không bật chỉ vì endpoint tồn tại.

### 3.3. Mã lỗi cần chuẩn hóa ở lớp API client

| HTTP | Ý nghĩa | Cách hiển thị đề xuất |
|---:|---|---|
| 401 | Thiếu hoặc sai API key | Phiên làm việc/integration credential không hợp lệ; không retry vô hạn; báo admin hệ thống |
| 422 | Path/query không hợp lệ | Lỗi tham số; kiểm tra client và không coi là decision |
| 502 | Backend không lấy/ghi được dữ liệu upstream hoặc approve thất bại | Banner lỗi hệ thống + nút retry có kiểm soát; không đổi thành `ESCALATE` giả |
| 5xx khác | Lỗi backend/gateway | Thông báo không thể hoàn tất, lưu correlation id nếu có |
| Network/timeout | Không nhận được kết quả chắc chắn | Trạng thái unknown; refetch pending/decision trước khi cho thao tác lại |

Nếu BFF bổ sung mã lỗi chuẩn (`code`, `message`, `correlation_id`), frontend nên hiển thị theo `code` và chỉ dùng message làm fallback.

---

## 4. Kiến trúc frontend đề xuất

### 4.1. Vị trí trong frontend hiện hữu

Tạo một bounded context/module, ví dụ:

```text
features/
└── cyberark-approver/
    ├── api/
    ├── components/
    ├── pages-or-routes/
    ├── hooks-or-services/
    ├── models/
    ├── permissions/
    ├── state/
    └── tests/
```

Tên thư mục phải tuân theo convention của frontend hiện hữu. Không tạo thêm một design system, HTTP client hoặc auth provider mới nếu hệ thống đã có sẵn.

### 4.2. Các lớp trách nhiệm

1. **API adapter/BFF client**
   - Gọi đúng endpoint và method.
   - Encode `request_id`.
   - Truyền `dry_run` tường minh.
   - Chuẩn hóa response/error về kiểu nội bộ.
   - Không chứa logic quyết định approve.

2. **Domain model/mapper**
   - Kiểu hóa `PendingRequest`, `Decision`, `CheckResult`, `AuditPage`.
   - Parse ISO-8601 có timezone.
   - Giữ raw timestamp nếu cần truy vết.
   - Không tự sửa `outcome` hoặc `status` từ response.

3. **Query/mutation state**
   - Quản lý loading, fetching, stale data, retry và cancellation.
   - Invalidate/refetch pending và decisions sau mutation.
   - Ngăn double-submit ở cùng request.

4. **Permission guard**
   - Dùng permission/role của hệ thống hiện hữu để kiểm soát quyền xem, evaluate, approve, batch apply.
   - Đây là lớp UX; backend/BFF vẫn phải enforce authorization.

5. **Presentation components**
   - Render dữ liệu, trạng thái và hành động.
   - Không gọi API trực tiếp trong component hiển thị.
   - Dùng component của design system sẵn có.

### 4.3. Trạng thái UI tối thiểu

Mỗi màn hình cần mô hình hóa rõ:

- `idle`
- `loading`
- `success`
- `empty`
- `refreshing`
- `error-retryable`
- `error-auth`
- `error-validation`
- `error-upstream`
- `mutation-pending`
- `unknown-after-timeout`

Không dùng một boolean `loading` duy nhất nếu nó khiến refresh danh sách che mất thao tác evaluate hoặc ngược lại.

---

## 5. Thiết kế màn hình và luồng người dùng

### 5.1. Màn hình danh sách Pending Requests

**Mục đích:** giúp operator nhanh chóng xem và chọn request cần đánh giá.

**Cột đề xuất:**

- Request ID
- Requester
- Safe
- Account
- Reason (truncate có tooltip/full view)
- Start / End theo timezone người dùng
- Status
- Last evaluated (nếu có dữ liệu local/cache; không giả định backend có field này)
- Action: `Xem chi tiết`, `Đánh giá`

**Hành vi:**

- Load danh sách khi mở trang.
- Có refresh thủ công; có thể polling thưa nếu product yêu cầu, nhưng phải hủy polling khi rời trang.
- Empty state giải thích “không có request pending”, không hiển thị như lỗi.
- Sau evaluate/apply, refetch pending để phản ánh trạng thái thật từ CyberArk.
- Nếu request biến mất sau refresh, thông báo request có thể đã được xử lý bởi operator khác.
- Không cho phép approve trực tiếp từ row nếu chưa có kết quả dry-run gần nhất.

**Bộ lọc phía client ở phiên bản đầu:** có thể lọc theo outcome/status sau khi đã tải dữ liệu; không tuyên bố đây là filter toàn bộ server khi backend chưa hỗ trợ.

### 5.2. Panel/trang chi tiết Access Request

Hiển thị:

- Thông tin request nguyên bản.
- Thời gian bắt đầu/kết thúc, timezone và duration tính được ở UI chỉ để tham khảo.
- Reason đầy đủ, giữ Unicode/tiếng Việt.
- Safe, account, requester, status.
- Kết quả evaluate gần nhất trong phiên làm việc.
- Danh sách `checks`, mỗi check gồm:
  - tên check;
  - pass/fail;
  - detail từ backend.
- `reasons` dạng danh sách lỗi/điều kiện chưa đạt.
- Actor hiện tại và thời điểm thao tác nếu có từ audit response.

**Không được:**

- Tự kết luận một request là hợp lệ chỉ vì `status=Pending`.
- Ẩn các check fail chỉ để giao diện “đẹp”.
- Sửa nội dung `detail` theo cách làm thay đổi ý nghĩa policy.
- Hiển thị secret hoặc token upstream.

### 5.3. Luồng Evaluate dry-run

1. Operator chọn một pending request.
2. UI hiển thị xác nhận nhẹ: “Đánh giá thử, chưa approve CyberArk”.
3. Gọi `POST ...?dry_run=true`.
4. Hiển thị `outcome`, `status`, `applied`, checks và reasons.
5. Nếu `APPROVE` và `applied=false`, hiện nút `Xác nhận approve`.
6. Nếu `ESCALATE`, disable nút approve và hiển thị lý do cần chuyển người có thẩm quyền.
7. Nếu có lỗi, hiển thị lỗi hệ thống và cho phép retry; không tạo decision giả trong state.

### 5.4. Luồng Approve thật

1. Chỉ cho phép bắt đầu khi kết quả dry-run đang hiển thị cho đúng `request_id`.
2. Re-check kết quả không quá cũ theo ngưỡng do product chốt, ví dụ 1–5 phút; nếu quá cũ phải evaluate lại.
3. Mở confirmation dialog nêu rõ:
   - request ID;
   - requester, safe, account;
   - thời gian truy cập;
   - outcome và các check đã pass;
   - cảnh báo: thao tác sẽ gọi Confirm trên CyberArk và có thể không hoàn tác được.
4. Disable nút trong lúc request đang chạy; chặn double-click.
5. Gọi `dry_run=false` với cùng request ID và actor.
6. Xử lý response:
   - `status=APPROVED`, `applied=true`: thông báo thành công, đóng/refresh request.
   - `status=NO_LONGER_PENDING`: báo request đã được xử lý nơi khác, refresh dữ liệu.
   - `status=ALREADY_PROCESSED`: báo thao tác trước đó đã được ghi nhận; refetch audit/pending.
   - `status=APPROVAL_FAILED` hoặc HTTP 502: báo chưa xác định/không hoàn tất; không tự retry approve ngay nếu chưa kiểm tra audit và trạng thái CyberArk.
   - `outcome=ESCALATE`: không coi là lỗi UI; giữ màn hình giải thích lý do và disable approve.
7. Sau mọi kết quả apply, refetch pending và decisions.

### 5.5. Batch dry-run và batch apply

Batch dry-run có thể hỗ trợ bằng bảng preview:

- Tổng số request.
- Số `APPROVE`.
- Số `ESCALATE`.
- Danh sách request và từng lý do.

Batch apply phải có:

- quyền riêng;
- feature flag hoặc cấu hình rollout;
- confirmation hiển thị số lượng và danh sách request;
- cảnh báo rằng các request có thể thay đổi trạng thái trong lúc xử lý;
- kết quả theo từng request, không chỉ một toast chung;
- cơ chế refresh sau khi hoàn tất.

Nếu chưa có yêu cầu rõ ràng, chỉ triển khai batch dry-run và để batch apply ở trạng thái disabled.

### 5.6. Màn hình Decision/Audit History

**Thông tin:**

- Timestamp `ts`, hiển thị local nhưng có thể xem UTC/raw khi cần.
- Request ID.
- Actor và trạng thái `actor_verified` nếu muốn phân biệt nhãn chưa xác thực.
- Outcome.
- Applied.
- Event (nếu cần phân biệt `decision`, `approval_started`, `approval_failed`, `approval_applied`).
- Checks và details.

**Cấu trúc state đề xuất:**

```ts
type HistoryState = {
  items: DecisionHistoryItem[];
  total: number;
  pageIndex: number;
  pageSize: number;
  status: "idle" | "loading" | "refreshing" | "success" | "empty" | "error";
  error?: ApiError;
};
```

**Hành vi:**

- Gọi `GET /decisions?limit={pageSize}&offset={pageIndex * pageSize}`.
- Lấy rows từ `response.items`, tổng số dòng từ `response.total`.
- Không truyền nguyên response object vào component table nếu table cần một array.
- Phân trang bằng `limit`/`offset`; không dùng `items.length` làm tổng số bản ghi.
- Mới nhất trước; backend đã reverse theo thứ tự ghi.
- Empty state khi `total === 0` và `items.length === 0`.
- Nếu `total > 0` nhưng `items.length === 0`, refetch trang đầu tiên.
- Có thể link từ request ID về chi tiết nếu request vẫn còn trong pending hoặc có route history.
- Sau evaluate/apply, refetch decisions từ `offset=0` để bản ghi mới nhất xuất hiện.
- Khi request đang refresh, giữ rows hiện tại và hiển thị trạng thái `refreshing`, không thay toàn bộ table bằng empty state.
- Không hiển thị audit log thô nếu có nguy cơ lộ nội dung nhạy cảm; dùng field allowlist.

**Acceptance criteria bắt buộc:**

1. Payload `{ total: 40, items: [...] }` hiển thị được các rows trong `items`.
2. Row đầu tiên hiển thị `request_id`, `actor`, `ts`, `outcome`, `applied` và số lượng checks.
3. `outcome=APPROVE` hiển thị là “Đạt điều kiện” hoặc nhãn tương đương, không đổi thành `APPROVED` trong dữ liệu.
4. `applied=false` vẫn hiển thị row lịch sử; không lọc row chỉ vì `applied` là false.
5. Timestamp đọc từ `ts`, không phải `timestamp`.
6. `total=0` hiển thị empty state; lỗi HTTP/network hiển thị error state riêng.
7. Chuyển trang gửi đúng `offset` và không gọi endpoint bằng `page` nếu BFF chưa hỗ trợ.
8. Test fixture phải kiểm tra response là object có `items`, không phải array.

---

## 6. Quy tắc hiển thị decision và status

| Field | Giá trị | Ý nghĩa UI |
|---|---|---|
| `outcome=APPROVE` | Đạt toàn bộ check | Có thể đề xuất approve; chưa đồng nghĩa đã apply |
| `outcome=ESCALATE` | Có ít nhất một check fail hoặc lỗi đánh giá | Chuyển xử lý thủ công; disable approve |
| `applied=false` | Chưa thực hiện side effect | Với dry-run là bình thường |
| `applied=true` | Backend đã gọi approve thành công | Hiển thị đã áp dụng |
| `status=EVALUATED` | Đã đánh giá | Chưa approve |
| `status=APPROVED` | Đã approve thành công | Kết thúc apply thành công |
| `status=NO_LONGER_PENDING` | Request thay đổi trước khi apply | Refresh và yêu cầu operator kiểm tra lại |
| `status=ALREADY_PROCESSED` | Process đã chống apply lặp | Không gọi lại liên tục |
| `status=APPROVAL_FAILED` | Confirm upstream thất bại | Cần kiểm tra lại; không coi là thành công |

Màu sắc chỉ là phụ trợ. Luôn dùng nhãn, icon và text để đáp ứng accessibility.

---

## 7. Bảo mật, quyền và dữ liệu nhạy cảm

### 7.1. Kiến trúc credential

Khuyến nghị:

```text
Browser -> Frontend BFF/API route -> CyberArk AI Approver -> CyberArk PVWA/ITSupport
```

- BFF lưu `API_KEY` ở server-side secret manager.
- Browser chỉ nhận session/token của hệ thống frontend hiện hữu.
- BFF kiểm tra user/role trước khi proxy các endpoint evaluate/apply.
- Tách quyền `view`, `evaluate`, `approve`, `batch-apply`.
- Không cho user tự gửi `X-Actor` từ form; BFF sinh từ authenticated identity.
- Dùng HTTPS end-to-end và cấu hình CA/trust đúng môi trường.

### 7.2. Chống lặp và chống CSRF

- Với BFF dùng cookie session: bật CSRF protection cho mutation, kiểm tra origin và SameSite phù hợp.
- Thêm idempotency/correlation mechanism ở BFF nếu hệ thống hiện hữu hỗ trợ; backend hiện chỉ có process-local guard, không nên coi đó là idempotency phân tán đầy đủ.
- Không retry tự động các mutation approve khi timeout nếu chưa xác định trạng thái.
- Áp dụng rate limit cho evaluate/apply/batch.

### 7.3. Logging và observability

Không log:

- API key;
- password/token PVWA/ITSupport;
- request/response chứa dữ liệu bí mật ngoài allowlist;
- full secret-bearing headers.

Nên log:

- correlation ID;
- request ID;
- operation (`list`, `evaluate-dry-run`, `apply`);
- user/actor đã được hệ thống chuẩn hóa;
- latency, HTTP status, outcome;
- lỗi kỹ thuật đã được redact.

---

## 8. Xử lý thời gian và dữ liệu

- Backend trả thời gian ISO-8601 có offset, thường là UTC (`+00:00`).
- API client phải parse thành kiểu datetime có timezone; không dùng `new Date(string)`/parser tùy tiện nếu framework không bảo đảm xử lý offset.
- Hiển thị timezone theo profile người dùng hoặc timezone hệ thống đã có; cho phép xem raw/UTC trong tooltip hoặc chi tiết.
- Không gửi lại timestamp từ UI trong endpoint hiện tại vì evaluate chỉ cần `request_id`.
- Không tính lại policy eligibility ở frontend để quyết định approve; các phép tính duration chỉ dùng hỗ trợ hiển thị.
- Giữ nguyên Unicode trong requester/reason/detail.
- `request_id` có thể chứa ký tự cần encode trong path.

---

## 9. Kế hoạch triển khai theo giai đoạn

### Giai đoạn 0 — Chốt yêu cầu và hợp đồng tích hợp

**Đầu ra:** tài liệu contract và quyết định kiến trúc.

- Xác định frontend hiện hữu dùng framework, routing, state/query, auth, design system nào.
- Chốt user roles và permission matrix.
- Xác nhận BFF/proxy ở đâu và ai quản lý secret.
- Đối chiếu các field response thực tế, đặc biệt `items`/`total`, `ts` so với tài liệu cũ; không giả định `/decisions` trả array trực tiếp.
- Tạo OpenAPI/schema hoặc contract fixture versioned cho 5 endpoint.
- Chốt timezone, polling, stale threshold và policy hiển thị lỗi.
- Xác nhận batch apply có trong release đầu hay không.
- Xác nhận dữ liệu nào được phép hiển thị cho từng role.

**Tiêu chí hoàn thành:** product, frontend, backend và security ký xác nhận contract/permission.

### Giai đoạn 1 — Nền tảng API client và model

- Tạo TypeScript/model tương đương cho response.
- Viết mapper datetime và error normalization.
- Tích hợp auth/session và BFF route.
- Thêm correlation ID nếu nền tảng hiện hữu có hỗ trợ.
- Viết unit tests cho query params, URL encoding, header, response mapping.

**Tiêu chí hoàn thành:** gọi được health/pending/decisions trên simulation hoặc mock mà không lộ secret.

### Giai đoạn 2 — Pending list và request detail

- Xây list, loading, empty, error, refresh.
- Xây detail panel/page.
- Hiển thị reason, thời gian, checks (nếu có), status và dữ liệu Unicode.
- Bổ sung permission guard `view`.
- Responsive và accessibility cơ bản.

**Tiêu chí hoàn thành:** operator có thể xem đầy đủ một request và phân biệt empty với error.

### Giai đoạn 3 — Dry-run evaluation

- Thêm action evaluate một request.
- Hiển thị kết quả theo check/reason.
- Disable approve với `ESCALATE`.
- Xử lý concurrent evaluate, cancellation, timeout và retry an toàn.
- Bổ sung audit refresh sau evaluate.

**Tiêu chí hoàn thành:** không có đường UI nào gọi apply khi operator chỉ chọn evaluate.

### Giai đoạn 4 — Approve thật và race-condition UX

- Confirmation dialog rõ side effect.
- Gọi `dry_run=false` chỉ sau xác nhận.
- Mapping các status `APPROVED`, `NO_LONGER_PENDING`, `ALREADY_PROCESSED`, `APPROVAL_FAILED`.
- Refetch pending/decisions sau mutation.
- Telemetry không chứa secret.

**Tiêu chí hoàn thành:** kiểm thử được double-click, refresh đồng thời, request bị xử lý bởi operator khác và timeout sau submit.

### Giai đoạn 5 — Audit history và batch dry-run

- Audit table phân trang.
- Link request ID và filter client-side nếu phù hợp.
- Batch dry-run preview.
- Chỉ phát triển batch apply sau khi permission, rollout và acceptance criteria được phê duyệt.

### Giai đoạn 6 — Hardening và release

- Security review BFF/CORS/CSRF/secret/logging.
- Accessibility review.
- Browser compatibility và responsive test.
- E2E trên simulation.
- Smoke test tại staging với sandbox/upstream được cấp phép.
- Runbook vận hành, rollback và incident handling.
- Feature flag rollout theo nhóm operator.

---

## 10. Chiến lược kiểm thử

### 10.1. Unit test

- Parse ISO-8601 có offset và hiển thị timezone.
- Mapper `DecisionOut` với `checks=[]`.
- Mapping `reasons` Unicode.
- Nút approve bị disable với `ESCALATE`, `applied=true`, status lỗi hoặc không có dry-run hiện hành.
- URL encode request ID.
- Error normalization cho 401/422/502/network timeout.
- Không retry mutation khi timeout theo chính sách đã chốt.

### 10.2. Component/integration test

- Pending list render đúng field.
- Empty state.
- Refresh sau apply.
- Confirmation dialog nêu đúng request.
- Double-click chỉ tạo một mutation đang hoạt động.
- Audit pagination dùng `limit`/`offset` đúng.
- Permission không cho user chỉ-view gọi action approve.

### 10.3. Contract test

Dùng fixture hoặc mock server kiểm tra:

- Header auth được thêm ở BFF, không xuất hiện ở browser bundle.
- `dry_run=true` là mặc định khi không truyền explicit.
- Response có `status`, `outcome`, `applied`, `reasons`, `checks`.
- Audit dùng field `ts` hiện tại hoặc contract mapping được chốt.
- Backend 401/422/502 được giữ đúng ngữ nghĩa.

### 10.4. E2E trên simulation

Sử dụng môi trường trong [SIMULATION.md](SIMULATION.md), không dùng credential thật. Các scenario cần kiểm thử:

| Scenario | Kỳ vọng frontend |
|---|---|
| `req-approve-001` | Dry-run APPROVE, sau xác nhận apply thành công |
| `req-vague-001` | ESCALATE, hiển thị reason, disable approve |
| `req-excluded-001` | ESCALATE do safe bị loại trừ |
| `req-no-cr-001` | APPROVE theo policy hiện tại |
| `req-confirmed-001` | Xử lý request không còn pending |
| Confirm failure | Hiển thị lỗi chưa hoàn tất, không báo thành công |
| Token expired once | Backend tự refresh; frontend nhận kết quả bình thường nếu retry backend thành công |
| Upstream timeout | Hiển thị lỗi/unknown, không tự approve |
| Empty pending | Empty state |

### 10.5. Accessibility và usability

- Keyboard navigation cho table, detail, dialog.
- Focus trap trong confirmation dialog.
- Màu pass/fail có text/icon bổ sung.
- Screen reader đọc được outcome và reason.
- Confirm dialog không dùng câu chữ mơ hồ như “Continue”; phải nêu rõ approve thật.
- Không làm mất form/page state khi refresh lỗi.

---

## 11. Tiêu chí nghiệm thu release đầu

Release đầu được coi là đạt khi:

- [ ] Người dùng có quyền xem mở được danh sách pending.
- [ ] Empty/loading/error state hoạt động đúng.
- [ ] Chi tiết request hiển thị đủ requester, safe, account, reason, start, end, status.
- [ ] Evaluate mặc định là dry-run và không thể approve chỉ bằng một click evaluate.
- [ ] Kết quả hiển thị outcome, applied, status, checks và reasons.
- [ ] `ESCALATE` không có nút approve khả dụng.
- [ ] Approve thật yêu cầu confirmation và gửi `dry_run=false`.
- [ ] Sau apply thành công, pending list và audit được refresh.
- [ ] `NO_LONGER_PENDING`, `ALREADY_PROCESSED`, `APPROVAL_FAILED` có thông báo riêng và không báo sai thành công.
- [ ] Lỗi 401, 422, 502 và timeout có cách xử lý rõ.
- [ ] API key không xuất hiện trong browser bundle, URL, storage hoặc client log.
- [ ] Actor lấy từ identity đã xác thực.
- [ ] Audit history phân trang đúng và hiển thị timestamp `ts`.
- [ ] E2E pass trên simulation cho các scenario approve/escalate/failure.
- [ ] Security, accessibility và QA sign-off hoàn tất.

---

## 12. Câu hỏi cần chốt trước khi bắt đầu coding

1. Frontend hiện hữu có BFF/server-side proxy hay browser sẽ gọi backend qua gateway nào?
2. Hệ thống identity hiện tại cung cấp claim/user ID nào để tạo `X-Actor`?
3. Các role nào được xem, evaluate, approve và batch apply?
4. Có yêu cầu người dùng xác nhận MFA/step-up authentication trước approve không?
5. Có được phép hiển thị đầy đủ reason, account và safe cho mọi role không?
6. Thời gian stale tối đa của kết quả dry-run là bao lâu?
7. Có cần polling không, và tần suất tối đa chấp nhận được là bao nhiêu?
8. Batch apply có nằm trong release đầu không? Nếu có, giới hạn số lượng mỗi lần là bao nhiêu?
9. Chuẩn notification, correlation ID, error tracking và audit UI của frontend hiện hữu là gì?
10. Contract response chính thức sẽ được version ở backend, BFF hay một package dùng chung?
11. Backend production sẽ mở CORS/HTTPS/reverse proxy như thế nào?
12. Quy trình xử lý khi frontend timeout sau khi backend đã gọi Confirm là gì?

---

## 13. Rủi ro và biện pháp giảm thiểu

| Rủi ro | Ảnh hưởng | Giảm thiểu |
|---|---|---|
| Đưa API key xuống browser | Lộ quyền gọi backend/approve | BFF, secret manager, review bundle và network trace |
| Người dùng click approve khi chưa evaluate | Side effect ngoài ý muốn | State machine UI + confirmation + backend vẫn enforce outcome |
| Request đổi trạng thái giữa evaluate và apply | Approve nhầm/stale decision | Backend re-fetch; UI xử lý `NO_LONGER_PENDING`, refetch |
| Timeout sau Confirm | Không biết approve đã thành công chưa | Không auto-retry; kiểm tra audit/pending và hiển thị unknown |
| Chỉ dùng màu outcome | Người dùng hiểu sai lý do | Render checks/reasons dạng text/icon/accessibility |
| Backend contract thay đổi | UI lỗi runtime | Contract test, schema versioning, mapper tập trung |
| Polling quá thường xuyên | Tải CyberArk/backend tăng | Polling thưa, backoff, pause khi tab ẩn, ưu tiên refresh sau mutation |
| Audit chứa dữ liệu nhạy cảm | Rò rỉ qua UI/log | Allowlist field, masking, role-based visibility |
| Backend health vẫn OK nhưng upstream hỏng | UI tưởng hệ thống sẵn sàng | Dùng pending/readiness check và hiển thị upstream error |
| Bật batch apply quá sớm | Nhiều request bị thay đổi cùng lúc | Feature flag, quyền riêng, dry-run preview, giới hạn số lượng |

---

## 13A. Nội dung triển khai frontend chi tiết

Phần này chuyển kế hoạch tổng quát thành backlog triển khai có thể giao cho frontend engineer. Repository hiện tại chỉ chứa backend; các file dưới đây là cấu trúc đề xuất trong frontend hiện hữu và phải tuân theo convention, router, design system, auth provider và query library đang dùng ở hệ thống đó.

### 13A.1. Cấu trúc module

```text
features/cyberark-approver/
├── api/
│   ├── cyberarkApproverClient.ts
│   ├── cyberarkApproverQueries.ts
│   └── cyberarkApproverErrors.ts
├── models/
│   ├── review.ts
│   └── permissions.ts
├── components/
│   ├── PendingRequestTable.tsx
│   ├── RequestReviewPanel.tsx
│   ├── CyberArkRequestSection.tsx
│   ├── ITSupportChangeSection.tsx
│   ├── TimeWindowComparison.tsx
│   ├── EvaluationSummary.tsx
│   ├── AIReviewCard.tsx
│   ├── AIReviewItem.tsx
│   ├── ReasonKnowledgeTab.tsx
│   ├── ReasonKnowledgeForm.tsx
│   ├── ReasonClassificationCard.tsx
│   ├── ReasonFeedbackDialog.tsx
│   ├── EvaluationChecks.tsx
│   ├── ReviewStatusBadge.tsx
│   └── ApproveConfirmationDialog.tsx
├── pages-or-routes/
│   ├── CyberArkApproverPage.tsx
│   └── CyberArkRequestRoute.tsx
├── hooks-or-services/
│   ├── usePendingRequests.ts
│   ├── useRequestReview.ts
│   ├── useApprovalActions.ts
│   ├── useReasonKnowledge.ts
│   └── useReasonClassification.ts
├── permissions/
│   └── cyberarkPermissions.ts
└── tests/
    ├── api/
    ├── components/
    └── e2e/
```

Không tạo HTTP client, state store, notification system hoặc design system riêng nếu frontend hiện hữu đã có các thành phần tương đương.

### 13A.2. TypeScript model và trạng thái review

Frontend phải dùng model typed, không dùng `any` cho response review:

```text
ReviewResponse
├── request_id
├── outcome: APPROVE | ESCALATE
├── applied: boolean
├── status
├── reasons: string[]
├── checks: CheckResult[]
├── ai_review: AIReview | null
├── request: CyberArkRequestSnapshot
├── itsupport: ITSupportEvidence
├── evaluated_at
└── snapshot_fingerprint

AIReview
├── status: completed | unavailable | disabled | misconfigured
├── verdict: meets_requirements | does_not_meet_requirements | uncertain | not_evaluated
├── summary: string
├── recommendation: string
├── items: AIReviewItem[]
├── reason_classification: ReasonClassification | null
├── model: string | null
└── error_code: string | null

ReasonClassification
├── status: completed | unavailable | disabled | misconfigured
├── category: string | null
├── matched_knowledge_id: string | null
├── confidence: high | medium | low | uncertain
├── explanation: string
├── model: string | null
└── error_code: string | null

AIReviewItem
├── check_name: string
├── assessment: pass | fail | uncertain
└── explanation: string

ITSupportEvidence
├── reference_id: string | null
├── retrieval: not_applicable | found | not_found | unavailable
├── change_request: ChangeRequestSnapshot | null
└── error_code: string | null
```

Mỗi request cần có state machine độc lập:

```text
idle
→ loading-review
→ review-ready
→ evaluate-pending
→ evaluated
→ approve-confirmation
→ apply-pending
→ applied

Lỗi có thể chuyển tới:
error-retryable
error-auth
error-upstream
unknown-after-timeout
stale-evaluation
no-longer-pending
```

Không dùng một biến `loading` chung cho cả danh sách, review và mutation. Không giữ kết quả dry-run của request A để hiển thị hoặc apply cho request B.

### 13A.3. API client và BFF

Frontend gọi BFF/server-side proxy của hệ thống hiện hữu:

```text
Browser session
    → Frontend BFF
        → CyberArk Agent
            → CyberArk PVWA + ITSupport
```

BFF phải:

- giữ `X-API-Key` ở server-side secret manager;
- tạo `X-Actor` từ authenticated identity, không lấy từ input tùy ý;
- kiểm tra quyền `view`, `evaluate`, `approve`;
- áp dụng CSRF/origin protection cho mutation nếu dùng cookie session;
- truyền `request_id` bằng URL encoding;
- giữ nguyên semantics `outcome`, `status`, `applied`, `retrieval`;
- trả correlation ID đã được chuẩn hóa nếu gateway có hỗ trợ.

Browser không được nhận hoặc lưu API key, token CyberArk, token ITSupport hay secret upstream trong bundle, URL, local/session storage, console log, analytics hoặc error tracker.

API client phải có các hàm:

```text
listPending()
getReview(requestId)
evaluate(requestId, dryRun = true)
applyApproval(requestId)
listDecisions(limit, offset)
```

`applyApproval()` luôn gửi `dry_run=false` một cách tường minh. Không retry tự động mutation khi timeout.

### 13A.4. Pending request table

Bảng danh sách hiển thị:

- Request ID;
- requester/full name;
- safe/account;
- target/platform;
- reason dạng preview nhưng có tooltip hoặc detail đầy đủ;
- access start/end theo timezone người dùng;
- trạng thái CyberArk;
- hành động `Xem chi tiết` và `Đánh giá`.

Hành vi:

1. Khi mở trang, tải danh sách với loading state riêng.
2. Mảng rỗng hiển thị empty state, không hiển thị như lỗi.
3. Refresh thủ công phải giữ lại dữ liệu cũ trong khi tải mới.
4. Sau evaluate/apply, refetch pending và audit.
5. Nếu request biến mất, hiển thị thông báo request có thể đã được xử lý ở nơi khác.
6. Không có nút approve trực tiếp trên table row.
7. Không gọi ITSupport cho toàn bộ danh sách; chỉ lấy review đầy đủ khi operator chọn request.

### 13A.5. Tab Dữ liệu lý do

Tab này dành cho operator có quyền quản trị dữ liệu tham khảo AI. Nó không phải màn hình quản trị policy và không được thay đổi kết quả policy engine.

#### Bố cục

- Header: tổng số bản ghi, trạng thái kho dữ liệu, nút `Thêm lý do`.
- Bộ lọc: ô tìm kiếm `search`, category, bật/tắt hiển thị bản ghi disabled.
- Bảng: `reason_text`, `category`, `guidance`, `enabled`, `updated_at`, actions.
- Form thêm/sửa: validate ngay theo giới hạn backend; hiển thị lỗi 409 khi trùng.
- Action `Tắt`: cần confirmation và giải thích đây là soft delete.
- Khu vực `Phân loại thử`: textarea reason, nút phân loại, card kết quả, nút feedback đúng/sai.
- Khu vực feedback history: dùng phân trang riêng, không trộn vào decision history.

#### State và hành vi

- State riêng cho list, mutation, classify và feedback; không dùng một biến `loading` chung.
- Khi mutation thành công: refetch từ `offset=0`, giữ filter hiện tại.
- Khi classify timeout/unavailable: hiển thị trạng thái không xác định, không tạo record giả.
- Khi feedback thành công: disable nút submit để chống double-submit và refetch feedback.
- Không hiển thị API key, endpoint gateway hoặc raw exception.
- Chỉ role được backend cấp quyền mới được tạo/sửa/tắt; UI permission chỉ là lớp UX.

#### Acceptance criteria

- [ ] Payload danh sách được đọc từ `items`/`total`, không coi response là array.
- [ ] Tìm kiếm, category, `limit`/`offset` được giữ khi chuyển trang.
- [ ] Tạo/sửa/tắt hiển thị đúng 201/404/409/422/503.
- [ ] Bản ghi disabled không bị xóa khỏi lịch sử khi người dùng bật bộ lọc.
- [ ] Phân loại thử hiển thị category, matched record, confidence và explanation.
- [ ] `status=unavailable` không bị hiển thị như phân loại thành công.
- [ ] Feedback `correct`/`incorrect` được gửi cùng prediction; không tự sửa record.
- [ ] Không có đường UI nào dùng phân loại lý do để tự approve.

### 13A.6. Request review panel

Panel/trang detail dùng layout hai cột trên desktop và xếp dọc trên màn hình nhỏ.

#### Cột CyberArk

Hiển thị đầy đủ field được backend allowlist:

- request ID;
- requester và full name;
- safe, account;
- operation, access type;
- target address, platform, policy;
- status và status title;
- confirmation count;
- access start/end, timezone và raw UTC khi cần;
- reason nguyên văn, không cắt mất nội dung.

#### Cột ITSupport

Luôn hiển thị retrieval badge bằng text:

| Retrieval | Nội dung |
|---|---|
| `not_applicable` | Lý do không tham chiếu CR |
| `found` | Đã lấy được CR và hiển thị snapshot |
| `not_found` | Có mã CR nhưng ITSupport không tìm thấy |
| `unavailable` | Timeout, lỗi upstream hoặc response không hợp lệ |

Khi `found`, hiển thị title, description, status, planned window, requester, owner, implementer, service/system/environment, priority/risk, stakeholders và approvals trong allowlist.

Khi `not_found` hoặc `unavailable`, phải hiển thị nguyên nhân nghiệp vụ/kỹ thuật đã chuẩn hóa và disable approve. Không render raw exception hoặc raw payload.

### 13A.6. Time window comparison

Tạo component riêng so sánh:

| Hạng mục | CyberArk | ITSupport | Kết quả |
|---|---|---|---|
| Bắt đầu | local + UTC | local + UTC | Trong/ngoài cửa sổ |
| Kết thúc | local + UTC | local + UTC | Trong/ngoài cửa sổ |
| Duration | thông tin tham khảo | cửa sổ CR | Không dùng để tự quyết định |

Kết quả phải có text như `Trong cửa sổ CR` hoặc `Vượt thời gian kết thúc CR 60 phút`. Màu sắc chỉ là tín hiệu phụ; luôn có icon có nhãn và nội dung cho screen reader.

### 13A.7. Khu vực đánh giá AI: giải thích đúng/sai từng điều kiện

Backend trả thêm `ai_review` trong response của review/evaluate. Đây là lớp giải thích để operator hiểu request đang đáp ứng hoặc vi phạm yêu cầu nào; `outcome` và các field `checks[].passed` của policy engine vẫn là nguồn quyết định chính thức. Frontend tuyệt đối không dùng `ai_review.verdict` để tự quyết định bật nút approve.

#### Bố cục đề xuất

Đặt một card **“Đánh giá AI”** ngay sau phần summary `APPROVE/ESCALATE` và trước danh sách chi tiết checks:

```text
┌─────────────────────────────────────────────────────────────┐
│ ĐÁNH GIÁ AI                                   [Completed]   │
│ Request chưa đáp ứng đầy đủ yêu cầu.                       │
│ Kết luận chính thức: ESCALATE                              │
│                                                             │
│ Khuyến nghị: Bổ sung lý do hoặc chuyển người có thẩm quyền │
│                                                             │
│ ✓ eligibility       Đạt       Request đang Pending...      │
│ ✕ reason            Không đạt Lý do còn thiếu thao tác...  │
│                                                             │
│ Model: gpt-5.6-luna · Đánh giá lúc: 09:02:11               │
└─────────────────────────────────────────────────────────────┘
```

Card phải hiển thị:

- Badge `status` bằng text:
  - `completed`: Đã đánh giá AI;
  - `unavailable`: AI không phản hồi hoặc gateway lỗi;
  - `disabled`: AI review chưa được cấu hình.
- `summary`: tóm tắt bằng tiếng Việt.
- `verdict`: kết luận diễn giải của AI, nhưng đặt cạnh **kết luận chính thức** lấy từ `outcome`.
- `recommendation`: hướng xử lý tiếp theo.
- `items`: một dòng cho **mỗi** policy check, gồm tên check, `assessment` và `explanation`.
- `model` nếu backend trả về; không hiển thị API key, endpoint nội bộ hoặc raw exception.

#### Quy tắc đối chiếu và ưu tiên hiển thị

1. Render toàn bộ `checks` từ backend trước hoặc song song với `ai_review.items`; không ẩn policy check vì AI có giải thích khác.
2. Ghép `ai_review.items[].check_name` với `checks[].name`, không ghép theo vị trí mảng.
3. `checks[].passed` là sự thật nghiệp vụ. Nếu AI trả `assessment` mâu thuẫn, UI phải hiển thị assessment theo policy check và thêm nhãn “AI giải thích không nhất quán” trong telemetry/diagnostic, không hiển thị AI như kết quả chính thức.
4. Nếu `checks[].passed=false`, summary chính thức phải là `ESCALATE` dù AI trả verdict nào.
5. Nếu `outcome=APPROVE` nhưng `ai_review.status=unavailable` hoặc `verdict=uncertain`, vẫn hiển thị `APPROVE` theo policy nhưng kèm cảnh báo “Chưa có giải thích AI”; không biến thành lỗi và không tự đổi outcome.
6. Nếu `outcome=ESCALATE`, `ai_review` chỉ giúp giải thích; nút approve vẫn bị disable.
7. `ai_review` null/thiếu field phải được xử lý tương thích ngược: hiển thị “Chưa có đánh giá AI”, vẫn render checks và reasons.

#### Trạng thái và nội dung hiển thị

| Trạng thái | Hiển thị đề xuất | Hành động UI |
|---|---|---|
| `completed` + `meets_requirements` | “AI nhận định request đáp ứng các điều kiện” | Chỉ cho phép đề xuất approve nếu `outcome=APPROVE`, `applied=false`, review chưa stale và operator có quyền |
| `completed` + `does_not_meet_requirements` | “AI nhận định request chưa đáp ứng điều kiện” | Hiển thị từng mục fail; disable approve khi outcome là `ESCALATE` |
| `completed` + `uncertain` | “AI chưa đủ cơ sở kết luận” | Giữ policy outcome; yêu cầu operator xem checks/reasons |
| `unavailable` | “Không lấy được đánh giá AI” + error chuẩn hóa | Có thể retry evaluate; không retry apply tự động |
| `disabled`/`not_evaluated` | “AI review chưa bật” | Không coi là lỗi policy; dùng checks/reasons |

#### Nội dung khi mở rộng từng check

Mỗi item AI nên có:

- tên hiển thị thân thiện và code policy ổn định từ `checks[]`;
- trạng thái chính thức `passed` từ policy check;
- giải thích AI từ `explanation`;
- `detail` và `evidence` chính thức của backend;
- nếu check liên quan CR, link/anchor tới bảng so sánh PSM với Scheduled Start/End của ITSupport.

Không cho phép AI explanation thay thế `detail` hoặc `evidence`. Dữ liệu evidence dài nên đặt trong accordion, escape text theo framework và không render HTML upstream bằng `dangerouslySetInnerHTML`.

#### Acceptance criteria cho phần đánh giá AI

- [ ] Card hiển thị đúng `status`, `summary`, `verdict`, `recommendation` và model.
- [ ] Mọi `checks[]` đều có dòng policy chính thức; mọi `ai_review.items[]` hợp lệ được ghép theo `check_name`.
- [ ] Mismatch giữa AI và policy không làm thay đổi `outcome` hoặc trạng thái nút approve.
- [ ] `unavailable`, `disabled`, `null` và response cũ không có `ai_review` đều có empty/fallback state rõ ràng.
- [ ] AI timeout không tạo decision giả và không tự kích hoạt apply.
- [ ] Người dùng nhìn thấy rõ phần nào đạt, phần nào không đạt, và lý do tương ứng.
- [ ] Screen reader đọc được status, pass/fail, summary và recommendation; màu không phải tín hiệu duy nhất.

### 13A.8. Evaluation checks và kết luận

`EvaluationChecks` render toàn bộ checks theo thứ tự backend trả về:

- tên check;
- code ổn định nếu có;
- pass/fail bằng text và icon;
- source (`policy`, `cyberark`, `itsupport`, `system`);
- detail nguyên văn;
- evidence có cấu trúc nếu có.

Không ẩn check fail. Không parse chuỗi `detail` để quyết định outcome. Khu vực kết luận phải phân biệt:

```text
APPROVE + applied=false  = đạt đánh giá, chưa gọi Confirm
APPROVE + applied=true   = đã approve thành công
ESCALATE                 = không được auto-approve
STALE_EVALUATION         = kết quả cũ, phải đánh giá lại
APPROVAL_FAILED          = chưa xác định thành công, cần reconcile
```

Danh sách `reasons` luôn hiển thị riêng bên dưới summary để người duyệt thấy rõ điều kiện chưa đạt.

### 13A.9. Approve flow

1. Operator mở review của một request.
2. Frontend chạy hoặc yêu cầu dry-run.
3. Lưu `request_id`, `evaluated_at`, `snapshot_fingerprint` cùng kết quả.
4. Chỉ bật action khi outcome là `APPROVE`, applied là `false`, review chưa stale, retrieval không phải `unavailable` và operator có quyền approve.
5. Mở confirmation dialog có request ID, requester, safe/account, thời gian, CR và cảnh báo gọi Confirm thật trên CyberArk.
6. Khóa nút trong lúc mutation chạy để chống double-click.
7. Gọi apply với `dry_run=false`.
8. Xử lý response theo status:
   - `APPROVED`: thông báo thành công, refetch pending/audit;
   - `NO_LONGER_PENDING`: request đã được xử lý nơi khác, refetch;
   - `STALE_EVALUATION`: yêu cầu evaluate lại;
   - `ALREADY_PROCESSED`: không gọi lại liên tục, refetch audit;
   - `APPROVAL_FAILED` hoặc timeout: hiển thị trạng thái chưa xác định, không tự retry;
   - `ESCALATE`: giữ review và disable approve.

Sau timeout phải reconcile bằng cách đọc lại pending/audit trước khi cho phép thao tác tiếp.

### 13A.10. Accessibility và bảo mật hiển thị

- Dialog phải có focus trap, nút đóng rõ và keyboard navigation.
- Focus chuyển tới summary sau evaluate/apply.
- Badge pass/fail có text, không phụ thuộc màu.
- Table có header semantics và row action label rõ.
- Reason/description dài dùng accordion hoặc expandable text nhưng không được mất dữ liệu.
- Escape HTML/text theo framework, không dùng `dangerouslySetInnerHTML` cho upstream content.
- Không ghi nội dung nhạy cảm vào telemetry mặc định.
- Mask field theo permission matrix đã được security phê duyệt.

### 13A.11. Frontend test cases và Definition of Done

#### API/mapper tests

- Parse đủ/thiếu field optional.
- Parse timezone và hiển thị local/UTC.
- Giữ Unicode.
- Map đủ bốn retrieval state.
- Không nhận raw secret field.
- Encode request ID.
- Giữ đúng 401/422/502/timeout semantics.

#### Component tests

- Render đủ hai cột dữ liệu.
- Render full reason/description.
- Render mọi check và failed reason.
- Render time comparison.
- Disable approve với `ESCALATE`, `unavailable`, stale hoặc applied.
- Dialog hiển thị đúng request đang được approve.
- Double-click chỉ tạo một mutation.
- Không suy luận outcome từ màu.

#### E2E simulation tests

- CR approved và nằm trong cửa sổ.
- CR Draft.
- CR không tồn tại.
- Không có CR.
- Lý do chung chung.
- Safe bị loại trừ.
- Request đã Confirmed.
- Token expired một lần.
- ITSupport timeout/500.
- Confirm failure.
- Timeout sau Confirm.
- Pending rỗng.

#### Definition of Done

- [ ] API model và mapper đã typed.
- [ ] BFF không làm lộ credential.
- [ ] Pending list có loading/empty/error/refresh.
- [ ] Review hiển thị đầy đủ CyberArk và ITSupport.
- [ ] Có bảng đối chiếu time window.
- [ ] Có toàn bộ checks/reasons/evidence.
- [ ] Dry-run tách biệt approve thật.
- [ ] Có stale/race-condition handling.
- [ ] Không auto-retry mutation sau timeout.
- [ ] Unit/component/E2E/accessibility tests pass.
- [ ] Product, security và QA sign-off.

## 13B. Yêu cầu bắt buộc về cập nhật tài liệu

Mỗi lần thêm tính năng, sửa lỗi, thay đổi hành vi, thay đổi API contract, thay đổi model/response, thay đổi policy, thay đổi permission, thay đổi luồng UI hoặc thay đổi cấu hình có ảnh hưởng đến hệ thống, người thực hiện **bắt buộc phải cập nhật tài liệu này trong cùng thay đổi**.

Yêu cầu thực hiện:

- Đối chiếu thay đổi với các phần contract API, kiến trúc, luồng người dùng, bảo mật, kiểm thử, acceptance criteria và Definition of Done có liên quan.
- Cập nhật mô tả, ví dụ request/response, trạng thái, mapping, tiêu chí nghiệm thu hoặc kế hoạch triển khai để phản ánh đúng behavior mới.
- Nếu thay đổi không ảnh hưởng frontend trực tiếp nhưng ảnh hưởng contract hoặc cách vận hành, vẫn phải bổ sung ghi chú tác động và hướng dẫn tích hợp tương ứng.
- Không đánh dấu task/PR là hoàn tất nếu code đã thay đổi nhưng tài liệu chưa được cập nhật hoặc chưa xác nhận rõ lý do không cần thay đổi tài liệu.
- Pull request/review checklist phải có mục xác nhận: `Đã cập nhật KE_HOACH_PHAT_TRIEN_FRONTEND_CYBERARK_AGENT.md` hoặc nêu rõ `Không áp dụng` kèm lý do.
- Thay đổi tài liệu phải được review cùng với code để tránh tài liệu mô tả sai contract thực tế.

## 14. Tài liệu và nguồn tham chiếu

- [README backend](../README.md)
- [Hợp đồng API CyberArk Agent](CYBERARK_API_ENDPOINTS.md)
- [Hướng dẫn simulation](SIMULATION.md)
- [Quy chuẩn review hệ thống](CODE_REVIEW_STANDARD.md)
- [FastAPI routes](../app/main.py)
- [Models](../app/models.py)
- [Approval service](../app/service.py)
- [Evaluator và policy checks](../app/evaluator.py)
- [API tests](../tests/test_api.py)
- [Check tests](../tests/test_checks.py)
- [Simulation flow tests](../tests/test_simulation_flow.py)

> Trước khi triển khai production, cần cập nhật tài liệu này khi API contract, permission model, BFF hoặc policy backend thay đổi.
