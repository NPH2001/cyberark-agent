# Backend handoff: Reason Knowledge cho CyberArk Agent

> **Mục đích:** tài liệu giao việc cho source/backend team triển khai API BFF để bật tab **Dữ liệu lý do AI** trên CyberArk Agent.
>
> **Trạng thái hiện tại (2026-12-21):** frontend đã có typed adapter và component `ReasonKnowledgeTab`, nhưng tab đang để dormant vì backend chưa có route, persistence, permission matrix và contract/security tests tương ứng. Không bật tab trong NAV trước khi các điều kiện bên dưới hoàn tất.

## 1. Phạm vi và nguyên tắc bắt buộc

Tính năng này quản lý dữ liệu tham khảo để giải thích/phân loại lý do truy cập CyberArk. Đây **không phải** policy engine và không được quyết định thay cho policy checks.

- Không gọi trực tiếp upstream từ browser; browser chỉ gọi BFF same-origin dưới `/api/security`.
- Không thêm đường ghi/approve/confirm CyberArk.
- Không dùng kết quả phân loại lý do để tự động bật nút approve, thay đổi `checks[].passed`, `outcome` hoặc `applied`.
- Feedback chỉ lưu dữ liệu để đánh giá/tinh chỉnh về sau; không huấn luyện model tức thời.
- Actor lấy từ session server-side bằng `current(request)`, không tin actor do client gửi.
- Token, API key, prompt đầy đủ và dữ liệu nhạy cảm phải đi qua cơ chế redact trước khi log/lưu lỗi.
- Route chỉ nhận dependency qua constructor/parameter; không tự mở SQLite, LLM client hoặc đọc `os.environ` trong handler.
- Dùng SQLite/store hiện có; không thêm ORM, queue, SMTP hay dịch vụ mới.

## 2. API BFF cần triển khai

Prefix chung:

```text
/api/security/reason-knowledge
```

Tất cả endpoint cần:

- đăng nhập hợp lệ;
- scope `security`;
- response JSON ổn định theo contract dưới đây;
- lỗi dùng HTTP status và `detail` thân thiện, không lộ credential/raw upstream payload.

### 2.1. Danh sách dữ liệu lý do

```http
GET /api/security/reason-knowledge?include_disabled=false&search=&category=&limit=20&offset=0
```

Query:

| Field | Kiểu | Mặc định | Giới hạn/ý nghĩa |
|---|---|---:|---|
| `include_disabled` | boolean | `false` | `false` chỉ lấy bản ghi enabled; `true` lấy cả bản ghi đã tắt |
| `search` | string | `""` | tìm không phân biệt hoa thường trong `reason_text`, `category`, `guidance` |
| `category` | string | `""` | lọc chính xác theo category sau khi trim |
| `limit` | integer | `20` | `1..100` |
| `offset` | integer | `0` | `>= 0` |

Response `200`:

```json
{
  "total": 2,
  "items": [
    {
      "id": "rk-01J...",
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

Quy ước:

- `total` là tổng số bản ghi sau filter, trước `limit/offset`.
- Sắp xếp ổn định: `updated_at DESC, id DESC`.
- `guidance` luôn là string, có thể là `""`.
- Không trả cột nội bộ, prompt, embedding, credential hoặc raw lỗi LLM.
- Nếu không có bản ghi, trả `200 {"total": 0, "items": []}`, không trả `404`.

### 2.2. Thêm dữ liệu lý do

```http
POST /api/security/reason-knowledge
Content-Type: application/json
X-ITSM-Agent: <CSRF token nếu dùng session cookie>
```

Body:

```json
{
  "reason_text": "Restart nginx do timeout port 443",
  "category": "incident",
  "guidance": "Nêu rõ dịch vụ và lỗi"
}
```

Validation sau khi trim để kiểm tra, nhưng lưu giá trị đã trim:

- `reason_text`: bắt buộc, 10–2000 ký tự;
- `category`: bắt buộc, 1–100 ký tự;
- `guidance`: mặc định `""`, tối đa 2000 ký tự.

Response `201`: trả một `ReasonKnowledgeItem` đầy đủ như mục 2.1.

Lỗi:

- `400` hoặc `422`: body/validation không hợp lệ;
- `409`: trùng dữ liệu đang enabled theo khóa nghiệp vụ đã thống nhất;
- `503`: store không khả dụng.

Khóa trùng nên được xác định rõ trong backend. Khuyến nghị dùng `(fold_vi(reason_text), fold_vi(category))` cho bản ghi enabled; không tạo bản ghi duplicate chỉ vì khác hoa thường/khoảng trắng.

### 2.3. Sửa dữ liệu lý do

```http
PATCH /api/security/reason-knowledge/{id}
Content-Type: application/json
```

- `{id}` chỉ nhận ID opaque hợp lệ; encode/decode an toàn, không cho path traversal.
- Body có cùng schema và validation như POST.
- Có thể sửa `reason_text`, `category`, `guidance`; không cho client sửa `id`, `enabled`, `created_at`, `updated_at`.
- Response `200`: bản ghi sau cập nhật.
- `404`: ID không tồn tại.
- `409`: vi phạm khóa trùng.
- `422`: validation.
- `503`: store không khả dụng.

### 2.4. Tắt mềm dữ liệu lý do

```http
DELETE /api/security/reason-knowledge/{id}
```

Đây là soft delete, không xóa lịch sử:

- cập nhật `enabled = 0` và `updated_at`;
- response `200`: bản ghi đầy đủ với `enabled: false`;
- gọi lại với bản ghi đã tắt phải idempotent hoặc trả `404` theo quyết định contract; khuyến nghị idempotent và trả bản ghi đã tắt;
- không cho xóa vật lý qua API này.

### 2.5. Phân loại lý do thử bằng AI

```http
POST /api/security/reason-knowledge/classify
Content-Type: application/json
```

Body:

```json
{
  "reason_text": "Restart nginx do timeout port 443"
}
```

Validation: không rỗng, tối đa 2000 ký tự. Không lưu reason tự do này vào knowledge trừ khi client gọi POST riêng.

Response `200` khi có kết quả:

```json
{
  "status": "completed",
  "category": "incident",
  "matched_knowledge_id": "rk-01J...",
  "confidence": "high",
  "explanation": "Lý do khớp với mẫu xử lý sự cố timeout",
  "model": "<model name>",
  "error_code": null
}
```

`status` chỉ nhận:

```text
completed | disabled | misconfigured | unavailable
```

`confidence` chỉ nhận:

```text
high | medium | low | uncertain
```

Quy ước status lỗi:

- `disabled`: tính năng AI bị tắt bằng cấu hình;
- `misconfigured`: thiếu/cấu hình sai dependency LLM;
- `unavailable`: timeout, lỗi mạng hoặc LLM không sẵn sàng.

Với status khác `completed`, trả `category: null`, `matched_knowledge_id: null`, `model: null` nếu không có giá trị an toàn, và `error_code` dạng ổn định (ví dụ `ai_disabled`, `ai_misconfigured`, `ai_unavailable`). Không trả stack trace/prompt/raw response.

Khuyến nghị kiến trúc:

- tạo protocol nhỏ, ví dụ `ReasonClassifier`, chỉ có phương thức phân loại cần thiết;
- service nhận `ReasonKnowledgeStore`, `ReasonClassifier` và clock qua dependency injection;
- test dùng fake classifier cho completed/timeout/misconfigured, không gọi LLM thật;
- classifier chỉ dùng knowledge enabled để tham khảo; không sửa policy decision.

### 2.6. Ghi feedback

```http
POST /api/security/reason-knowledge/feedback
Content-Type: application/json
```

Body:

```json
{
  "reason_text": "Restart nginx do timeout port 443",
  "feedback": "incorrect",
  "reason_id": "rk-01J...",
  "request_id": null,
  "predicted_category": "incident",
  "actual_category": "change",
  "comment": "Category thực tế là change"
}
```

Quy tắc:

- `feedback` chỉ nhận `correct` hoặc `incorrect`;
- `reason_text` bắt buộc, tối đa 2000 ký tự;
- `reason_id`, `request_id`, `predicted_category`, `actual_category`, `comment` là nullable;
- khi `feedback = incorrect`, bắt buộc có ít nhất `actual_category` hoặc `comment` sau trim;
- chuỗi rỗng nullable phải normalize thành `null`;
- `request_id` nếu có phải kiểm tra format, không dùng để đọc dữ liệu tùy ý;
- actor lấy từ `current(request).username`;
- không gửi lại feedback trùng cho cùng kết quả trong cùng phiên ở frontend; backend vẫn phải chịu được retry an toàn.

Response `201`: một `ReasonFeedbackItem`:

```json
{
  "id": "fb-01J...",
  "reason_text": "Restart nginx do timeout port 443",
  "feedback": "incorrect",
  "reason_id": "rk-01J...",
  "request_id": null,
  "predicted_category": "incident",
  "actual_category": "change",
  "comment": "Category thực tế là change",
  "created_at": "2026-12-18T09:02:00+00:00",
  "actor": "sec.admin"
}
```

### 2.7. Đọc lịch sử feedback

```http
GET /api/security/reason-knowledge/feedback?limit=20&offset=0
```

- `limit`: `1..100`, mặc định `20`;
- `offset >= 0`, mặc định `0`;
- sắp xếp `created_at DESC, id DESC`;
- response `{ "total": number, "items": ReasonFeedbackItem[] }`;
- không trả prompt, token hoặc dữ liệu ngoài allowlist;
- danh sách rỗng trả `200`, không trả `404`.

## 3. Phân quyền và audit

Tab frontend dự kiến chỉ hiển thị cho user có `scope=security` và `role=admin`. Backend vẫn phải kiểm tra độc lập, không dựa vào việc ẩn nút trên frontend.

Khuyến nghị permission matrix:

| Endpoint | security scope | role tối thiểu | Ghi chú |
|---|---:|---:|---|
| `GET reason-knowledge` | bắt buộc | `viewer` | có thể nâng lên `admin` nếu dữ liệu bị coi là quản trị nội bộ |
| `POST reason-knowledge` | bắt buộc | `admin` | thay đổi knowledge dùng chung |
| `PATCH reason-knowledge/{id}` | bắt buộc | `admin` | thay đổi knowledge dùng chung |
| `DELETE reason-knowledge/{id}` | bắt buộc | `admin` | soft delete |
| `POST reason-knowledge/classify` | bắt buộc | `viewer` | không ghi dữ liệu; nếu auth policy chỉ cho POST là operator thì khai báo ngoại lệ rõ ràng |
| `POST reason-knowledge/feedback` | bắt buộc | `operator` | ghi feedback và actor |
| `GET reason-knowledge/feedback` | bắt buộc | `admin` | có actor, dữ liệu đánh giá nội bộ |

Nếu sản phẩm chốt rằng toàn bộ tab chỉ dành cho admin, áp dụng `admin` cho cả hai GET để đồng nhất với NAV. Quyết định cuối cùng phải được phản ánh trong `api/auth.py`, không kiểm tra role thủ công rải trong từng handler.

Ghi audit cho POST/PATCH/DELETE knowledge và POST feedback, tối thiểu gồm:

- actor server-side;
- action (`reason_knowledge.create|update|disable|feedback`);
- record id nếu có;
- outcome success/failure;
- timestamp;
- không ghi toàn bộ reason nếu có thể chứa secret/token; dùng redact hoặc bản rút gọn an toàn.

Không ghi API key, password, LLM token, raw upstream response hay full exception có credential.

## 4. SQLite persistence và migration

Tạo store riêng, ví dụ `backend/src/itsm_agent/store/reason_knowledge.py`, thay vì đặt SQL trong `api/security.py`.

### 4.1. Bảng knowledge

```sql
CREATE TABLE IF NOT EXISTS security_reason_knowledge (
    id           TEXT PRIMARY KEY,
    reason_text  TEXT NOT NULL,
    category     TEXT NOT NULL,
    guidance     TEXT NOT NULL DEFAULT '',
    enabled      INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_security_reason_knowledge_enabled_updated
    ON security_reason_knowledge (enabled, updated_at DESC);
CREATE INDEX IF NOT EXISTS ix_security_reason_knowledge_category
    ON security_reason_knowledge (category);
```

Search text có thể dùng `LIKE`/`fold_vi` theo quy mô hiện tại; chưa cần FTS nếu chưa có yêu cầu đo được. Nếu dùng uniqueness index, phải thống nhất cách normalize tiếng Việt và khoảng trắng trước khi lưu.

### 4.2. Bảng feedback

```sql
CREATE TABLE IF NOT EXISTS security_reason_feedback (
    id                  TEXT PRIMARY KEY,
    reason_text         TEXT NOT NULL,
    feedback            TEXT NOT NULL CHECK (feedback IN ('correct', 'incorrect')),
    reason_id           TEXT,
    request_id          TEXT,
    predicted_category  TEXT,
    actual_category     TEXT,
    comment             TEXT,
    created_at          TEXT NOT NULL,
    actor               TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_security_reason_feedback_created
    ON security_reason_feedback (created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_security_reason_feedback_reason
    ON security_reason_feedback (reason_id, created_at DESC);
```

Migration phải chạy an toàn khi mở DB hiện hữu (`CREATE TABLE IF NOT EXISTS`/migration pattern đang dùng trong `store/__init__.py`). Store phải dùng lock/connection hiện có và expose các thao tác đọc/ghi cần thiết; không để API tự viết SQL.

## 5. Tổ chức module đề xuất

Không làm `api/security.py` phình thêm nhóm chức năng mới. Tách theo ranh giới hiện có:

```text
backend/src/itsm_agent/
  api/security_reason_knowledge.py       # BFF routes, request/response models, auth dependency
  security/reason_knowledge.py          # service + ReasonClassifier protocol
  store/reason_knowledge.py             # SQLite schema/methods
```

Điểm lắp ráp trong `api/__init__.py` truyền store, classifier và `auth.authorize` vào router. Không tạo LLM client trong route. Nếu classifier gọi provider ngoài, client cụ thể được tạo ở composition root/config và truyền vào service.

Tên module có thể thay đổi, nhưng phải giữ các ranh giới:

- API: parse request, auth, gọi service, map lỗi HTTP;
- service: validation/nghiệp vụ phân loại/feedback, không tự mở DB;
- store: SQL và model persistence;
- classifier: adapter LLM có thể thay bằng fake.

## 6. Mapping với frontend hiện tại

Frontend adapter đã chuẩn bị các call sau; backend cần giữ đúng path/shape hoặc cập nhật adapter cùng một thay đổi:

```text
GET    api/security/reason-knowledge?include_disabled=&search=&category=&limit=&offset=
POST   api/security/reason-knowledge
PATCH  api/security/reason-knowledge/{id}
DELETE api/security/reason-knowledge/{id}
POST   api/security/reason-knowledge/classify
POST   api/security/reason-knowledge/feedback
GET    api/security/reason-knowledge/feedback?limit=&offset=
```

Parser frontend yêu cầu:

- knowledge item có đủ `id`, `reason_text`, `category`, `guidance`, `enabled`, `created_at`, `updated_at`;
- page có `total` number và `items` array;
- classification có status/confidence thuộc enum nêu trên và `explanation` là string;
- feedback có `id`, `reason_text`, `feedback`, `created_at`; các field còn lại nullable.

Chỉ sau khi backend contract tests pass mới bật lại trong frontend:

- lazy import `ReasonKnowledgeTab`;
- thêm `reason-knowledge` vào `Tab`, `NAV`, `HASH_TABS`;
- render component trong `App.tsx`;
- nhãn menu: **Dữ liệu lý do AI**.

## 7. Test bắt buộc

### Store

- tạo, đọc phân trang, filter enabled/disabled, search và category;
- cập nhật và soft delete;
- duplicate sau normalize trả lỗi đúng;
- feedback lưu actor/server timestamp và đọc phân trang;
- migration chạy trên DB trống và DB hiện hữu;
- concurrent access không làm hỏng connection/transaction.

### Service/classifier

- input hợp lệ/không hợp lệ;
- classifier completed, disabled, misconfigured, unavailable/timeout;
- LLM error không làm request treo và không lộ secret;
- không có classifier thật trong unit test;
- classification không thay đổi policy decision.

### API/auth

- thiếu session/token, sai scope và sai role đều bị từ chối;
- GET/POST/PATCH/DELETE đúng permission matrix;
- CSRF cho mutation dùng session cookie;
- response shape đúng contract;
- `409`, `422`, `404`, `503` map đúng;
- actor luôn lấy từ current principal, bỏ qua actor giả trong body/header;
- không gọi upstream CyberArk cho các route knowledge;
- audit có action/actor và không chứa credential/raw payload.

### Contract/integration

- test FastAPI với fake store + fake classifier;
- test frontend `api.reasonKnowledge.test.ts` hiện có phải pass khi chạy against contract;
- test deep-link chỉ được bật sau khi route backend tồn tại;
- kiểm tra empty state, retry và pagination boundary (`offset` vượt cuối).

## 8. Acceptance criteria

- [ ] Bảy endpoint trong mục 2 hoạt động dưới `/api/security`.
- [ ] Scope/role/CSRF được kiểm tra ở server; không tin frontend.
- [ ] Knowledge và feedback lưu SQLite qua store riêng; có migration an toàn.
- [ ] Tắt là soft delete; không có API xóa vật lý.
- [ ] Classification có fake/test được, lỗi được chuẩn hóa và không ảnh hưởng quyết định approve.
- [ ] Không log token, credential, raw LLM response hoặc raw upstream payload.
- [ ] Có audit cho mutation và actor lấy từ session.
- [ ] Có unit/API/contract/security tests như mục 7.
- [ ] `npm run typecheck`, frontend tests và backend tests pass sau khi bật tab.
- [ ] Cập nhật `docs/KE_HOACH_PHAT_TRIEN_FRONTEND_CYBERARK_AGENT.md` và tài liệu API khi contract thực tế được chốt.

## 9. Thứ tự triển khai đề xuất

1. Chốt permission matrix và response/error contract.
2. Thêm schema/migration + store tests.
3. Thêm service/classifier protocol + fake tests.
4. Thêm BFF router + auth/audit/security tests.
5. Nối router tại composition root và chạy contract tests.
6. Bật tab frontend/deep-link trong một thay đổi riêng hoặc sau khi backend sẵn sàng.
7. Chạy full test/build và cập nhật tài liệu contract chính thức.
