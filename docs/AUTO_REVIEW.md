# Tự động quét và đánh giá request (Auto review)

Tham khảo quy trình "Tự động phân loại" của itsm-agent (scan → check → classify → gate chờ
người), áp dụng cho CyberArk với ràng buộc của [AGENT.md](../AGENT.md): **tự động chỉ đánh
giá, không bao giờ duyệt hay từ chối**. Duyệt thật vẫn qua
`POST /requests/{id}/human-decision` gắn với `snapshot_fingerprint` người duyệt đã xem.

## Luồng mỗi lượt

```
list_pending ─▶ sync hàng đợi ─▶ chọn request tới lượt ─▶ đánh giá song song ─▶ lưu kết quả
  (1 lần)        mới → queued      ≤ MAX_PER_CYCLE,          ≤ CONCURRENCY      evaluated /
                 đổi → queued      giờ bắt đầu sớm nhất      (policy + AI)      thử lại / failed
                 mất → closed      trước
```

- Một lượt chạy mỗi `AUTO_REVIEW_INTERVAL_SECONDS` khi công tắc bật, ngay khi bật công tắc,
  hoặc ngay khi bấm "Chạy ngay" (kể cả khi đang tắt). Có khoá trong process và lease trong
  store nên không bao giờ chạy chồng, kể cả nhiều replica/worker uvicorn dùng chung DB.
- Request chỉ được đánh giá lại khi một trường duyệt (`APPROVAL_FIELDS`) đổi, khi nó quay lại
  pending, khi kết quả cũ hơn `RESULT_TTL_SECONDS` (mặc định 30 phút: cửa sổ truy cập, giới
  hạn 24 giờ, trạng thái CR và AI có thể đã đổi), hoặc khi người duyệt bấm "Đánh giá lại".
  `failed` không tự đánh giá lại theo TTL.
- Mỗi request được đọc lại chi tiết (`get_request`) trước khi đánh giá, như "Đánh giá thử":
  danh sách pending có thể thiếu trường, và `snapshot_fingerprint` trong hàng đợi phải dùng
  được cho `human-decision`. Mỗi lần đánh giá tốn thêm một lượt gọi PVWA.
- Lỗi đánh giá được thử lại sau `RETRY_BASE_SECONDS`, gấp đôi mỗi lần (tối đa 1 giờ); quá
  `MAX_ATTEMPTS` lần thì `failed`, chờ người bấm "Đánh giá lại".
- Lỗi tạm cũng được thử lại như vậy dù evaluator vẫn trả kết quả: không lấy được CR từ
  ITSupport (`CR_UNAVAILABLE`), lỗi khi đánh giá policy (`EVALUATION_ERROR`), AI Review không
  trả lời (`AI_UNAVAILABLE`). Kết quả thiếu dữ liệu vẫn được lưu để người duyệt xem. AI
  `disabled`/`misconfigured` là cấu hình, không thử lại.
- Không lưu được kết quả (store lỗi) thì ghi là lỗi `STORE_ERROR`; request đang `running` mà
  không ghi được gì sẽ quay về `queued` ở cuối lượt hoặc đầu lượt sau, không chờ khởi động lại.
- Lỗi đọc danh sách pending không đóng request nào; lỗi được ghi vào `last_cycle.error`.
- Mỗi lượt đánh giá ghi audit như "Đánh giá thử", với actor `auto-review via ai-approver`.
- Worker giữ lease gia hạn mỗi 30 giây trong lượt; worker khác gặp lease còn hạn thì bỏ qua
  lượt đó (`last_cycle` không đổi). Worker treo/chết quá 120 giây thì worker khác tiếp quản.
- Khởi động lại giữa lượt: request `running` quay về `queued` ở lượt kế tiếp nhận được lease
  (chậm nhất 120 giây nếu process chết mà không trả lease).

Trạng thái: `queued` → `running` → `evaluated` | `queued` (chờ thử lại) | `failed`;
`closed` khi request không còn pending.

## API (cần `X-API-Key`; `X-Actor` được ghi lại nhưng chưa xác thực)

| Method | Path | Mô tả |
|---|---|---|
| GET | `/auto-review/status` | Công tắc, người đổi gần nhất, lịch sử bật/tắt, lượt gần nhất, số request theo trạng thái, cấu hình |
| PUT | `/auto-review/enabled` | `{"enabled": bool}`; lưu bền, ghi người đổi |
| POST | `/auto-review/run` | Chạy một lượt ngay (202); 503 khi worker không chạy |
| GET | `/auto-review/items?state=&limit=&offset=` | Hàng đợi kèm kết quả policy, AI Review, số ý kiến; `generated_at` là lúc đọc trang theo đồng hồ approver (UTC), để bên gọi tính tuổi `evaluated_at` mà không dựa vào đồng hồ của mình |
| POST | `/auto-review/items/{id}/requeue` | Đánh giá lại; 404 không có, 409 đã đóng/đang chạy |
| GET | `/requests/{id}/comments` | Ý kiến bổ sung, mới nhất trước |
| POST | `/requests/{id}/comments` | `{"comment": str ≤1000, "snapshot_fingerprint"?: hex64}`; 404 khi request không có trong hàng đợi và không đọc được trên CyberArk; 409 khi đã đủ 50 ý kiến |

`/capabilities` có thêm `auto_review_available` (store dùng được và cấu hình hợp lệ, dù
công tắc bật hay tắt) và `auto_review_enabled` cùng giá trị (tên cũ, giữ tới khi ITSM chuyển
sang tên mới; **không** có nghĩa công tắc đang bật: xem `GET /auto-review/status`). Cấu hình
ngoài giới hạn: worker không chạy, các endpoint cần worker trả 503 nêu biến sai; xem hàng đợi
và ý kiến vẫn được, duyệt tay không bị ảnh hưởng.

Ý kiến bổ sung và kết quả trong hàng đợi chỉ để tham khảo; policy không đọc chúng.

Mỗi lần bật/tắt ghi thêm một dòng `event: auto_review_toggle` (`enabled`, `actor`) vào audit
JSONL; dòng này không có `request_id`. Mỗi lượt xoá request `closed` quá
`RETENTION_DAYS` ngày cùng ý kiến của nó, và ý kiến cũ của request không còn trong hàng đợi;
lịch sử quyết định trong audit JSONL không bị xoá.

## Cấu hình

| Biến | Mặc định | Giới hạn |
|---|---|---|
| `AUTO_REVIEW_DB_PATH` | `/data/auto_review.db` | |
| `AUTO_REVIEW_WORKER_ENABLED` | `true` | `false`: không chạy worker (chỉ API đọc) |
| `AUTO_REVIEW_DEFAULT_ENABLED` | `false` | chỉ dùng tới khi có người bật/tắt; sau đó `status.enabled_source = "switch"` và khởi động ghi cảnh báo nếu giá trị đã lưu khác biến này |
| `AUTO_REVIEW_INTERVAL_SECONDS` | `30` | 10–3600 |
| `AUTO_REVIEW_CONCURRENCY` | `2` | 1–8 |
| `AUTO_REVIEW_MAX_PER_CYCLE` | `10` | 1–100 |
| `AUTO_REVIEW_MAX_ATTEMPTS` | `3` | 1–10 |
| `AUTO_REVIEW_RETRY_BASE_SECONDS` | `60` | 5–3600 |
| `AUTO_REVIEW_RESULT_TTL_SECONDS` | `1800` | 60–86400 |
| `AUTO_REVIEW_RETENTION_DAYS` | `30` | 1–3650 |

Chọn `CONCURRENCY` theo giới hạn của LiteLLM gateway và ITSupport; mỗi request đánh giá có thể
chờ LLM tới `CYBERARK_AGENT_LLM_TIMEOUT` giây, nên một lượt dài tối đa khoảng
`MAX_PER_CYCLE / CONCURRENCY × LLM_TIMEOUT`.

Worker chạy trong process API. Nhiều replica/worker uvicorn dùng chung `AUTO_REVIEW_DB_PATH`
an toàn nhờ lease (chỉ một lượt chạy tại một thời điểm); SQLite chỉ dùng được khi các replica
cùng một máy/volume. Có thể đặt `AUTO_REVIEW_WORKER_ENABLED=false` ở replica không cần worker.
