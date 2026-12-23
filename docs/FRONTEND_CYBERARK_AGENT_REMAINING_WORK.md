# Công việc frontend/BFF còn lại cho CyberArk Agent

> **Cập nhật 22/12/2026:** Các mục A–G bên dưới đã được triển khai và kiểm thử trên checkout `../itsm-agent` (nhánh `feature/cyberark-frontend`), không phải nested repo `itsm-agent/`. Tên file thực tế là `frontend/src/components/ReasonKnowledge.tsx` và `frontend/src/reasonKnowledgeApi.ts`. Route Reason Knowledge của BFF nằm ở `backend/src/itsm_agent/api/security_reasons.py`, contract ở `backend/src/itsm_agent/security/contracts.py`. Trạng thái từng mục, kết quả test/E2E/benchmark và phần còn tồn đọng: xem `.omx/plans/cyberark-frontend-verification.md`. Nội dung bên dưới được giữ lại làm đặc tả gốc.

> Phạm vi: tài liệu backlog tích hợp cho nested repo `/home/adminapp/cyberark-agent/itsm-agent/`.
> Đợt thay đổi backend root không sửa các file trong nested repo này.

## Trạng thái backend root

Backend root `/home/adminapp/cyberark-agent/` đã cung cấp các route sau với API key server-side:

- `GET /requests/pending`
- `GET /decisions?limit=&offset=`
- `POST /requests/{request_id}/evaluate` (chỉ dry-run; `dry_run=false` đã gỡ, trả 410)
- `GET /requests/{request_id}/review`
- `POST /requests/{request_id}/reconcile`
- `POST /requests/process-pending` (chỉ dry-run; `dry_run=false` đã gỡ, trả 410)
- `GET|POST|PATCH|DELETE /reason-knowledge...`
- `POST|GET /reason-knowledge/feedback...`

Lưu ý:

- `GET /requests/{request_id}/review` thực tế là `GET`, không phải `POST`.
- Không còn batch apply: `X-Batch-Admin-Key` và `BATCH_APPLY_*` không còn tác dụng; `/capabilities` luôn trả `batch_apply_enabled=false`.
- Public rich request fields dùng `full_name` và `policy`.
- `itsupport.change_request.approvals` được normalize thành `string[]` để UI không render object thành `[object Object]`.
- Feedback history chỉ trả các field allowlist; không phụ thuộc field audit nội bộ `event`.

## A. BFF phải hoàn thiện gateway và route

Các file dự kiến:

- `itsm-agent/backend/src/itsm_agent/api/security.py`
- `itsm-agent/backend/src/itsm_agent/security/gateway.py`
- `itsm-agent/backend/tests/test_itsm_agent_security.py`
- `itsm-agent/backend/tests/test_itsm_agent_security_gateway.py`

### A1. Reason Knowledge

Thêm gateway method và BFF route cho:

```text
GET    /api/security/reason-knowledge
POST   /api/security/reason-knowledge
PATCH  /api/security/reason-knowledge/{id}
DELETE /api/security/reason-knowledge/{id}
POST   /api/security/reason-knowledge/classify
POST   /api/security/reason-knowledge/feedback
GET    /api/security/reason-knowledge/feedback
```

Yêu cầu:

- BFF dùng API key root ở server-side.
- Mutation Reason Knowledge chỉ cho admin và BFF mới thêm `X-Reason-Admin-Key`.
- Browser không biết `X-API-Key`, `X-Reason-Admin-Key` hoặc CyberArk credential.
- Encode `id` an toàn trước khi tạo upstream URL.
- Chuẩn hóa lỗi upstream thành `401`, `403`, `404`, `409`, `422`, `502`, `503`, `504` phù hợp.
- Không trả raw upstream payload hoặc exception text chứa secret.
- BFF có thể giữ contract frontend hiện tại `limit/offset` cho Reason Knowledge.

### A2. Review và reconciliation

Thêm vào `ApproverGateway`/`HttpApprover`:

```text
review(request_id) -> decision snapshot
reconcile(request_id, actor) -> decision snapshot
```

Thêm BFF routes:

```text
GET  /api/security/requests/{request_id}/review
POST /api/security/requests/{request_id}/reconcile
```

Yêu cầu:

- `review` chỉ đọc và không gọi evaluate ngầm.
- `reconcile` chỉ dùng sau timeout/502/504 hoặc trạng thái chưa xác định.
- Không tự động gọi lại mutation approve sau timeout.
- Giới hạn request ID như route hiện tại, không cho path traversal hoặc query injection.
- Review response phải giữ các nhóm `request`, `itsupport`, `checks`, `reasons`, `outcome`, `applied`, `status`, `evaluated_at`, `snapshot_fingerprint`, `ai_review`.

### A3. Batch apply (đã gỡ 22/12/2026)

Đã gỡ ở cả root (`process-pending?dry_run=false` trả 410), BFF (route `POST /api/security/process-pending/approve`, cấu hình `ITSM_AGENT_CYBERARK_BATCH_APPLY_ENABLED`/`ITSM_AGENT_CYBERARK_BATCH_ADMIN_KEY`) và frontend (nút "Duyệt thật tất cả"). Chỉ còn "Đánh giá thử tất cả".

## B. Frontend API adapter

File chính: `itsm-agent/frontend/src/api.ts`.

### B1. Adapter review/reconcile

Thêm hàm riêng:

```ts
getCyberArkRequestReview(requestId: string): Promise<ApproverDecision>
reconcileCyberArkRequest(requestId: string): Promise<ApproverDecision>
```

Adapter phải:

- dùng `encodeURIComponent(requestId)`;
- parse response allowlist và reject malformed response;
- không expose raw upstream payload;
- giữ `applied` và `status` độc lập với `outcome`;
- phân biệt `EVALUATED`, `APPROVED`, `NO_LONGER_PENDING`, `ALREADY_PROCESSED`, `STALE_EVALUATION`, `APPROVAL_FAILED` và các trạng thái unknown.

### B2. Chuẩn hóa model

- Dùng `full_name` và `policy` theo contract backend root.
- `approvals` phải là `string[]` hoặc một schema object đã được normalize rõ ràng; không dùng `.join()` trực tiếp trên object.
- Kiểm tra parser không âm thầm bỏ các field rich detail cần cho màn hình.
- Không parse hoặc render secret, token, password hoặc raw evidence không nằm trong allowlist.

## C. Access Approval và history

Các file chính:

- `itsm-agent/frontend/src/components/useAccessApproval.ts`
- `itsm-agent/frontend/src/components/AccessApproval.tsx`
- `itsm-agent/frontend/src/components/AccessDecisions.tsx`
- `itsm-agent/frontend/src/components/AccessParts.tsx`

Yêu cầu:

1. Sau mỗi evaluate, approve hoặc batch evaluate/apply, refetch pending và decision history thay vì chỉ phát event/local update.
2. Sau `502/504` approval:
   - hiển thị trạng thái chưa xác định;
   - không báo thành công;
   - không tự gọi approve lại;
   - tải lại pending, audit và review/reconcile trước khi cho thao tác tiếp.
3. Review detail phải dùng review adapter riêng, không dùng evaluate để tải detail.
4. Giữ synchronous ref guard chống double-click cho evaluate, approve và batch actions.
5. Chỉ hiển thị đã approve khi `applied === true` hoặc `status === "APPROVED"`.
6. `outcome === "APPROVE"` không tự đồng nghĩa side effect đã xảy ra.
7. Không dùng AI review hoặc reason classification để bật/tắt quyền approve.
8. Filter audit phải ghi rõ chỉ lọc trong page hiện tại nếu backend chưa hỗ trợ server-side filter.

## D. Reason Knowledge UI

File chính: `itsm-agent/frontend/src/components/ReasonKnowledgeTab.tsx`.

Nếu BFF chưa triển khai đầy đủ, phải ẩn tab và chặn deep-link `#reason-knowledge`. Chỉ bật mock với `VITE_CYBERARK_MOCK=true` trong development/test; tuyệt đối không bật mock production.

Khi API đã sẵn sàng:

- Thêm empty-state rõ ràng khi `total === 0`.
- Khi trang hiện tại rỗng nhưng `total > 0`, quay về trang đầu.
- Có loading, refreshing, error và retry riêng cho list, mutation, feedback history và classification.
- Classification timeout/unavailable phải có retry có giới hạn; retry phải gọi lại classification, không chỉ reload reason list.
- `save`, `classify`, `disable`, `sendFeedback` cần synchronous mutation guard, không chỉ dựa vào state `busy`.
- Chống feedback lặp cho cùng một classification/result trong một session bằng stable key, ví dụ reason text + matched ID + predicted category + classification result.
- `incorrect` bắt buộc actual category hoặc comment; trường không có giá trị gửi `null`, không gửi chuỗi rỗng.
- Feedback history phải hiển thị reason, kết quả, predicted category, actual category, comment, actor nếu có và timestamp.
- Sau create/update/delete thành công phải reload đúng page và chỉ báo thành công sau khi response backend hợp lệ.
- Hiển thị rõ feedback chỉ được ghi nhận, không huấn luyện model tức thời.

## E. Permission và production gating

Các file dự kiến:

- `itsm-agent/frontend/src/App.tsx`
- `itsm-agent/frontend/src/api.ts`
- auth/feature-flag module hiện có

Acceptance criteria:

- User không có security scope không thấy và không mở được các tab CyberArk.
- User không có admin không thấy Reason Knowledge mutation controls.
- Khi BFF route chưa sẵn sàng, Reason Knowledge tab không xuất hiện trong NAV và hash deep-link bị từ chối hoặc chuyển về tab an toàn.
- UI guard chỉ là UX; BFF vẫn enforce scope/role và backend root vẫn enforce API key/admin key.
- Không lưu API key, batch-admin key hoặc token trong bundle, localStorage, sessionStorage hay URL.

## F. Test bắt buộc

### BFF/gateway

- route mapping đúng method/path/query/header;
- API key không xuất hiện trong response/log;
- admin key chỉ được thêm server-side;
- request ID được encode/validate;
- upstream `401/403/404/409/422/502/503/504` được map đúng;
- timeout được phân biệt là unknown outcome;
- review không gây evaluate;
- reconcile không gọi approve.

### Frontend adapter/component

- parser success và malformed response;
- Reason Knowledge list/search/category/include-disabled/pagination;
- create/update/delete và validation/duplicate/permission/storage errors;
- classification đủ các status `completed`, `disabled`, `misconfigured`, `unavailable` và confidence;
- classification retry có giới hạn;
- feedback correct/incorrect và incorrect thiếu dữ liệu;
- feedback duplicate và double-click chỉ tạo một request;
- comment/actor/empty history render đúng;
- evaluate/approve refetch pending + decisions;
- timeout không tự retry mutation;
- `applied=false` không render thành approved;
- AI mismatch chỉ là cảnh báo;
- không render secret/raw upstream payload.

## G. Điều kiện nghiệm thu end-to-end

Chỉ coi frontend hoàn thiện khi:

1. Browser chỉ gọi BFF, không gọi root backend/CyberArk trực tiếp.
2. BFF route tồn tại cho mọi adapter đang được bật trong UI.
3. Reason Knowledge hoặc được proxy thật đầy đủ, hoặc bị ẩn/gating hoàn toàn trong production.
4. Review/reconcile hoạt động qua BFF và không tạo side effect ngoài thao tác được yêu cầu.
5. Batch apply bị kiểm soát bởi cả BFF permission/flag và backend root feature flag/admin key.
6. Pending/audit/review được refresh sau mutation và timeout xử lý theo trạng thái chưa xác định.
7. Test frontend/BFF pass; không có secret trong bundle, request URL, log hoặc response.

## File cần đọc khi triển khai

- `itsm-agent/frontend/src/App.tsx`
- `itsm-agent/frontend/src/api.ts`
- `itsm-agent/frontend/src/components/AccessApproval.tsx`
- `itsm-agent/frontend/src/components/AccessDecisions.tsx`
- `itsm-agent/frontend/src/components/AccessParts.tsx`
- `itsm-agent/frontend/src/components/ReasonKnowledgeTab.tsx`
- `itsm-agent/frontend/src/components/useAccessApproval.ts`
- `itsm-agent/backend/src/itsm_agent/api/security.py`
- `itsm-agent/backend/src/itsm_agent/security/gateway.py`
- `itsm-agent/backend/tests/test_itsm_agent_security.py`
- `itsm-agent/backend/tests/test_itsm_agent_security_gateway.py`
