# Prompt phát triển Frontend CyberArk Agent

Bạn là Senior Frontend Engineer phụ trách hoàn thiện module CyberArk Agent trong repo `d:/itsm-agent`.

## 1. Bối cảnh

Frontend CyberArk đã phát triển một phần các tính năng sau:

- Danh sách access request đang pending.
- Tìm kiếm và lọc pending phía client.
- Xem chi tiết request CyberArk.
- Đánh giá thử bằng dry-run.
- Xác nhận trước khi approve thật.
- Xử lý stale evaluation, race condition, timeout và request đã được xử lý bởi người khác.
- Đánh giá thử toàn bộ pending.
- Approve batch khi user là admin và backend bật feature flag.
- AI Review giải thích kết quả policy.
- Lịch sử decision/audit có phân trang và lọc phía client.
- Tab Reason Knowledge gồm CRUD, phân loại lý do bằng AI và feedback.

Các route BFF hiện đã có và không được phá vỡ:

```text
GET  /api/security/pending
GET  /api/security/decisions?page=&page_size=
POST /api/security/requests/{request_id}/evaluate
POST /api/security/requests/{request_id}/approve
POST /api/security/process-pending/evaluate
POST /api/security/process-pending/approve
```

> Cập nhật 22/12/2026: route `POST /api/security/requests/{request_id}/approve` (duyệt không kèm snapshot) đã được gỡ theo yêu cầu. Duyệt thật một yêu cầu chỉ qua `POST /api/security/requests/{request_id}/human-decision` kèm `snapshot_fingerprint`. `POST /api/security/process-pending/approve` (duyệt hàng loạt) cũng đã gỡ; chỉ còn `process-pending/evaluate` (dry-run).

Backend hiện chưa có các API sau:

```text
GET    /api/security/reason-knowledge
POST   /api/security/reason-knowledge
PATCH  /api/security/reason-knowledge/{id}
DELETE /api/security/reason-knowledge/{id}
POST   /api/security/reason-knowledge/classify
POST   /api/security/reason-knowledge/feedback
GET    /api/security/reason-knowledge/feedback
GET    /api/security/requests/{request_id}/review
```

Vì vậy, không được giả định các API còn thiếu đã hoạt động trong production. Nếu backend chưa được triển khai, phải dùng adapter/mock riêng cho development/test hoặc ẩn/gating UI bằng feature flag.

## 2. Tài liệu và file cần đọc trước khi code

Đọc các file sau trước khi thay đổi code:

```text
frontend/src/App.tsx
frontend/src/api.ts
frontend/src/components/AccessApproval.tsx
frontend/src/components/AccessDecisions.tsx
frontend/src/components/AIReviewCard.tsx
frontend/src/components/ReasonClassificationCard.tsx
frontend/src/components/ReasonKnowledgeTab.tsx
frontend/src/components/useAccessApproval.ts
frontend/src/components/accessRules.ts
frontend/src/components/accessDecisionFilters.ts
backend/src/itsm_agent/api/security.py
backend/src/itsm_agent/security/gateway.py
backend/tests/test_itsm_agent_security.py
docs/CYBERARK_API_ENDPOINTS.md
docs/KE_HOACH_PHAT_TRIEN_FRONTEND_CYBERARK_AGENT.md
```

Không sửa code trước khi xác định rõ route nào đang hoạt động thật và route nào chỉ có ở frontend/mock.

## 3. Mục tiêu

Hoàn thiện frontend CyberArk theo các nguyên tắc:

1. Không làm hỏng các luồng pending, evaluate, approve, batch và audit đang hoạt động.
2. Không để component React gọi `fetch` trực tiếp.
3. API key, token CyberArk, token ITSupport và credential chỉ được giữ ở BFF/server-side.
4. Frontend không tự quyết định policy hoặc tự approve request.
5. `checks[].passed`, `outcome` và `applied` là dữ liệu quyết định chính thức.
6. AI Review chỉ có vai trò giải thích.
7. Không báo thành công nếu backend chưa xác nhận side effect.
8. Không gọi API upstream CyberArk trực tiếp từ browser.
9. Không bật UI production cho API chưa tồn tại.
10. Mọi thay đổi phải có test và cập nhật tài liệu liên quan.

## 4. Tính năng cần hoàn thiện

### 4.1. Tab Reason Knowledge

Hoàn thiện hoặc giữ ở trạng thái dormant tùy tình trạng backend.

Nếu backend chưa sẵn sàng:

- Ẩn tab khỏi NAV.
- Chặn deep-link tới `reason-knowledge`.
- Không để người dùng mở được màn hình rồi nhận lỗi 404.
- Có feature flag rõ ràng cho môi trường development/mock.

Nếu backend đã chốt contract, hoàn thiện các chức năng sau:

#### Danh sách lý do

Hiển thị:

- Nội dung lý do.
- Category.
- Guidance.
- Trạng thái enabled/disabled.
- Thời gian cập nhật.
- Nút sửa.
- Nút tắt mềm.

Hỗ trợ:

- Tìm kiếm theo `reason_text`, `category`, `guidance`.
- Lọc category.
- Hiển thị/ẩn bản ghi disabled.
- Phân trang.
- Loading, refreshing, empty, error và retry.
- Không coi danh sách rỗng là lỗi.
- Nếu trang hiện tại rỗng nhưng `total > 0`, tải lại từ trang đầu.

API contract:

```http
GET /api/security/reason-knowledge?include_disabled=false&search=&category=&limit=20&offset=0
```

Response:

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

#### Thêm lý do

```http
POST /api/security/reason-knowledge
```

Body:

```json
{
  "reason_text": "Restart nginx do timeout port 443",
  "category": "incident",
  "guidance": "Nêu rõ dịch vụ và lỗi"
}
```

Validation phía UI phải khớp backend:

- `reason_text`: 10–2000 ký tự.
- `category`: 1–100 ký tự.
- `guidance`: tối đa 2000 ký tự.

Xử lý:

- Disable nút khi đang submit.
- Chặn double-submit.
- Hiển thị lỗi `409` duplicate.
- Hiển thị lỗi `422` validation.
- Hiển thị lỗi `503` storage/service unavailable.
- Sau khi thành công, reset form và tải lại trang đầu.

#### Sửa lý do

```http
PATCH /api/security/reason-knowledge/{id}
```

Yêu cầu:

- Encode ID bằng `encodeURIComponent`.
- Có nút hủy.
- Khóa form khi đang lưu.
- Reload sau khi lưu thành công.
- Không tự báo thành công nếu backend trả lỗi.

#### Tắt lý do

```http
DELETE /api/security/reason-knowledge/{id}
```

Đây là soft-delete.

Yêu cầu:

- Có confirmation dialog.
- Nói rõ bản ghi sẽ bị tắt, không xóa khỏi lịch sử.
- Chỉ user có quyền phù hợp mới thấy nút.
- Kết quả thành công phải có `enabled=false`.

### 4.2. Phân loại lý do bằng AI

API:

```http
POST /api/security/reason-knowledge/classify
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
  "category": "incident",
  "matched_knowledge_id": "rk-abc",
  "confidence": "high",
  "explanation": "Lý do khớp với mẫu xử lý sự cố timeout",
  "model": "gpt-5.6-luna",
  "error_code": null
}
```

Hỗ trợ các status:

```text
completed
_disabled
misconfigured
unavailable
```

Lưu ý: giá trị thực tế là `disabled`, không phải `_disabled`; danh sách trên chỉ là các trạng thái cần hỗ trợ gồm `completed`, `disabled`, `misconfigured`, `unavailable`.

Hỗ trợ confidence:

```text
high
medium
low
uncertain
```

UI phải:

- Hiển thị status, category, confidence, explanation và model.
- Có trạng thái chưa phân loại.
- Có retry có kiểm soát khi timeout/unavailable.
- Không retry vô hạn.
- Không dùng classification để tự bật nút approve.
- Không dùng classification để thay thế policy checks.

### 4.3. Feedback cho classification

API:

```http
POST /api/security/reason-knowledge/feedback
```

Body mẫu:

```json
{
  "reason_text": "Restart nginx do timeout port 443",
  "feedback": "incorrect",
  "reason_id": "rk-abc",
  "request_id": null,
  "predicted_category": "incident",
  "actual_category": "change",
  "comment": "Category thực tế là change"
}
```

Quy tắc:

- `feedback` chỉ nhận `correct` hoặc `incorrect`.
- Với `incorrect`, bắt buộc có `actual_category` hoặc `comment`.
- Giá trị rỗng phải gửi `null`, không gửi chuỗi rỗng nếu contract yêu cầu nullable.
- Không cho gửi lặp nhiều lần cho cùng kết quả trong một phiên.
- Hiển thị thông báo đã ghi nhận.
- Nói rõ feedback không huấn luyện model tức thời.

### 4.4. Lịch sử feedback

API:

```http
GET /api/security/reason-knowledge/feedback?limit=20&offset=0
```

Response:

```json
{
  "total": 10,
  "items": [
    {
      "id": "feedback-1",
      "reason_text": "Restart nginx do timeout port 443",
      "feedback": "correct",
      "reason_id": "rk-abc",
      "request_id": null,
      "predicted_category": "incident",
      "actual_category": "incident",
      "comment": "Khớp với xử lý sự cố",
      "created_at": "2026-12-18T09:00:00+00:00",
      "actor": "operator@example"
    }
  ]
}
```

Hiển thị:

- Lý do.
- Feedback đúng/sai.
- Category dự đoán.
- Category thực tế.
- Comment.
- Actor nếu có.
- Timestamp.
- Phân trang, empty, loading, error và retry.

### 4.5. Read-only review cho một request

Tài liệu upstream có endpoint review nhưng BFF hiện chưa expose đầy đủ. Chỉ kết nối API này khi backend đã chốt contract.

API dự kiến:

```http
GET /api/security/requests/{request_id}/review
```

Frontend adapter nên có hàm riêng:

```ts
getCyberArkRequestReview(requestId: string)
```

Response cần hỗ trợ các nhóm dữ liệu:

```text
request
itsupport
checks
reasons
outcome
applied
status
evaluated_at
snapshot_fingerprint
ai_review
```

`itsupport` cần phân biệt:

```text
not_applicable
found
not_found
unavailable
```

Mỗi check có thể có:

```text
name
code
passed
detail
source
evidence
```

Yêu cầu:

- Không gọi evaluate ngầm chỉ để tải detail.
- Không trả hoặc render raw upstream payload.
- Không render password, token, credential hoặc secret.
- Nếu review chưa có API, hiển thị trạng thái backend chưa hỗ trợ hoặc dùng mock rõ ràng trong development.
- Không suy luận policy ở frontend.

### 4.6. AI Review trong màn hình approve

Frontend đã có `AIReviewCard` để hiển thị:

- Status.
- Verdict.
- Summary.
- Recommendation.
- AI item theo từng policy check.
- Reason classification.
- Model và error code.
- Cảnh báo mismatch giữa AI review và policy check.

Quy tắc bắt buộc:

- Ghép AI item với check bằng `check_name`, không ghép theo index.
- Mismatch chỉ là cảnh báo hiển thị.
- Không dùng verdict AI để bật/tắt approve.
- `checks[].passed`, `outcome` và `applied` luôn là authoritative.
- Nếu thiếu `ai_review`, hiển thị “Chưa có đánh giá AI”, không coi là lỗi policy.

### 4.7. Feedback cho AI Review trong màn hình approve

`FeedbackCard` hiện đang disabled vì chưa có persistence API.

Không được bật nút cho đến khi có contract chính thức gồm:

- Endpoint.
- Request/response schema.
- Permission.
- Persistence.
- Audit actor.
- Chống gửi lặp.
- Error handling.

Không dùng nhầm endpoint feedback của Reason Knowledge cho AI Review.

## 5. Giữ nguyên luồng approve hiện có

Không được thay đổi semantics của các route đang hoạt động:

- Evaluate là dry-run, không tạo side effect.
- Approve thật luôn cần confirmation dialog.
- Không approve nếu outcome là `ESCALATE`.
- `outcome=APPROVE` không đồng nghĩa đã apply.
- Chỉ `applied=true` hoặc `status=APPROVED` mới được hiển thị là đã approve.
- Không retry tự động mutation approve sau timeout.
- Sau evaluate/apply phải refetch pending và decision history.
- Chặn double-click.

Frontend phải hiển thị riêng các status:

```text
EVALUATED
APPROVED
NO_LONGER_PENDING
ALREADY_PROCESSED
STALE_EVALUATION
APPROVAL_FAILED
```

Khi timeout hoặc HTTP `502/504`:

- Hiển thị trạng thái chưa xác định.
- Không báo thành công.
- Không tự gọi approve lại.
- Refetch pending/audit/review trước khi cho thao tác tiếp.

## 6. Phân trang và filter

BFF hiện dùng:

```text
page
page_size
```

Gateway/upstream có thể dùng:

```text
limit
offset
```

Không được trộn hai contract ở frontend. Frontend phải dùng đúng contract BFF hiện tại, trừ khi API contract được chốt lại chính thức.

Audit filter hiện chỉ lọc dữ liệu của trang đang tải. UI phải ghi rõ phạm vi này hoặc chỉ triển khai server-side filter sau khi backend hỗ trợ query params.

Không hiển thị filter client-side như thể đã lọc toàn bộ lịch sử.

## 7. Kiến trúc code

### API adapter

- Component không gọi `fetch` trực tiếp.
- API adapter xử lý URL, query, encode ID, parse response và normalize error.
- Không đặt business rule approve trong API adapter.
- Không dùng `any` cho model mới nếu có thể định nghĩa type rõ ràng.

### Hook/service

Quản lý:

- Loading.
- Refreshing.
- Empty.
- Retry.
- Cancellation.
- Race condition.
- Mutation pending.
- Invalidate/refetch.
- Double-submit.

### Presentation component

Chỉ chịu trách nhiệm:

- Render dữ liệu.
- Render action.
- Render loading/error/empty state.
- Nhận callback từ hook/service.

Không gọi API trực tiếp và không tự quyết định policy.

### Mock

Nếu backend chưa có API, tạo mock adapter hoặc mock server riêng cho development/test.

Mock phải mô phỏng cả các lỗi production:

```text
401
403
404
409
422
502
503
504
timeout
malformed response
```

Không bật mock trong production. Không làm mock dễ dãi hơn backend thật.

## 8. Bảo mật

- Không đưa API key CyberArk vào JavaScript bundle.
- Không lưu API key trong localStorage/sessionStorage.
- Không đưa API key/token vào URL.
- Không log API key, token, password hoặc raw secret payload.
- Browser chỉ gọi BFF bằng session hiện hữu.
- Actor lấy từ authenticated identity, không nhận actor tùy ý từ form.
- Mutation phải tuân theo CSRF protection hiện có.
- UI permission guard chỉ là UX; backend vẫn phải enforce quyền.

## 9. Test bắt buộc

### Reason Knowledge

- List thành công.
- Empty state.
- Search/category/include-disabled.
- Pagination.
- Create/update/delete.
- Validation.
- Duplicate `409`.
- `404`, `422`, `503`.
- Retry.
- Double-submit.

### Classification

- `completed`.
- `disabled`.
- `misconfigured`.
- `unavailable`.
- Các mức confidence.
- Không dùng classification để approve.
- Timeout không tạo decision giả.

### Feedback

- Correct.
- Incorrect có actual category.
- Incorrect có comment.
- Từ chối incorrect khi thiếu cả hai.
- Không gửi lặp.
- Pagination history.

### Review và AI

- Có/không có `ai_review`.
- Check pass/fail.
- Evidence found/not_found/unavailable.
- AI mismatch không đổi outcome.
- Không render secret/raw payload.

### Approval regression

- Dry-run không tạo side effect.
- Approve cần confirmation.
- Không approve `ESCALATE`.
- `applied=false` không bị coi là approved.
- Double-click chỉ tạo một mutation.
- Timeout không tự retry.
- Request đã được operator khác xử lý.
- Refresh pending và audit sau mutation.

## 10. Acceptance criteria

Hoàn thành khi:

- Không có component nào gọi API trực tiếp.
- Không có API key/token/credential trong browser.
- Tab Reason Knowledge không gọi endpoint chưa triển khai trong production.
- Nếu backend chưa sẵn sàng, tab bị ẩn/gating hoặc chạy mock rõ ràng.
- Reason Knowledge có đầy đủ loading, empty, error, retry và pagination.
- Classification không thể tự quyết định approve.
- AI Review chỉ có vai trò giải thích.
- Feedback AI Review vẫn disabled nếu chưa có API chính thức.
- Luồng evaluate/approve/batch hiện có không bị thay đổi semantics.
- Timeout approve không gây retry side effect tự động.
- Test frontend pass.
- Tài liệu ghi rõ API thật, API mock và API đang chờ backend.

## 11. Báo cáo sau khi hoàn thành

Trả về báo cáo gồm:

1. File đã thay đổi.
2. Component/hook/API adapter đã thêm hoặc sửa.
3. API đang dùng thật.
4. API đang dùng mock.
5. API còn chờ backend.
6. Permission đã áp dụng.
7. Test đã chạy và kết quả.
8. Các phần chưa được bật trong production.
9. Các rủi ro hoặc contract cần backend/product owner xác nhận.

Không commit hoặc push nếu chưa được yêu cầu rõ ràng.
