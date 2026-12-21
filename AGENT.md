# Quy chuẩn phát triển CyberArk Agent

Tài liệu này là **quy định bắt buộc khi thay đổi repository**. Quy chuẩn chi tiết và checklist review nằm tại [docs/CODE_REVIEW_STANDARD.md](docs/CODE_REVIEW_STANDARD.md).

## 1. Nguyên tắc ưu tiên

Khi các nguyên tắc xung đột, ưu tiên theo thứ tự:

1. Bảo mật, tuân thủ và bảo vệ dữ liệu đặc quyền.
2. Tính đúng đắn của quyết định nghiệp vụ.
3. Fail closed và khả năng audit/truy vết.
4. KISS.
5. SOLID.
6. DRY.
7. YAGNI.

Không được dùng DRY, SOLID hoặc AI làm lý do làm giảm tính đơn giản, khả năng giải thích hoặc an toàn của luồng phê duyệt.

## 2. Quy tắc bắt buộc trong source code

### SOLID

- Mỗi module, class hoặc function chỉ có một trách nhiệm chính.
- Logic nghiệp vụ phải tách khỏi I/O, HTTP client, SDK và file storage.
- Evaluator và policy check chỉ phụ thuộc vào port/protocol; dependency bên ngoài phải được inject.
- Adapter phải chuẩn hóa dữ liệu upstream về model nội bộ và tuân thủ cùng hợp đồng lỗi.
- Không tạo interface lớn; mỗi port chỉ chứa các thao tác mà consumer thực sự sử dụng.
- Thêm policy hoặc adapter mới không được làm hỏng hành vi của policy/adapter hiện có.

### DRY

- Mỗi quy tắc nghiệp vụ, trạng thái, mã lỗi và mapping chỉ có một nguồn sự thật.
- Không parse cùng một payload ở nhiều layer.
- Chỉ gom code khi các đoạn có cùng ý nghĩa và thay đổi cùng nhau; không tạo abstraction sớm để xử lý trùng lặp tình cờ.

### KISS

- Giữ luồng đánh giá tường minh: lấy dữ liệu → chạy check → tổng hợp → audit → áp dụng side effect.
- Ưu tiên guard clause, kiểu dữ liệu rõ ràng và function có tên theo nghiệp vụ.
- Không thêm framework, design pattern, cơ chế retry/cache/realtime hoặc tầng trung gian nếu yêu cầu hiện tại chưa cần.
- Không nuốt exception. Lỗi phải có mã lỗi, được audit và đi theo nhánh an toàn.

### YAGNI

- Mỗi thay đổi phải phục vụ một yêu cầu, lỗi production, yêu cầu bảo mật hoặc hợp đồng tích hợp đã xác nhận.
- Không thêm field, config, interface, plugin hoặc khả năng mở rộng chỉ để “dùng sau này”.
- Tính năng chưa có use case phải để ở backlog, không code trước.

## 3. Quy tắc riêng của hệ thống phê duyệt đặc quyền

- Policy engine xác định là nguồn quyết định duy nhất cho `APPROVE` hoặc `ESCALATE`.
- AI chỉ được giải thích/tóm tắt kết quả; AI không được thay đổi outcome, bỏ qua check hoặc tự approve.
- Bất kỳ lỗi, timeout, dữ liệu thiếu, dữ liệu không hợp lệ hoặc upstream không sẵn sàng nào cũng phải fail closed.
- `outcome=APPROVE` chỉ là kết quả đánh giá; chỉ `applied=true` mới chứng minh side effect approve đã thành công.
- `dry_run=true` không được tạo side effect.
- Không log hoặc trả về API key, password, token, secret hay raw payload không cần thiết.
- Chỉ lưu dữ liệu upstream theo allowlist; audit phải có request, actor, thời điểm, outcome, checks và lỗi/evidence cần thiết.
- Không tin dữ liệu hoặc actor do UI tự nhập; backend vẫn là nơi quyết định quyền và outcome cuối cùng.

## 4. Quy tắc thay đổi code

Trước khi sửa:

- Xác định acceptance criteria, tác động bảo mật, side effect và cách xử lý lỗi.
- Đọc code/test hiện tại và giữ tương thích với hợp đồng API đang dùng.
- Không ghi đè hoặc hoàn tác thay đổi chưa được yêu cầu.

Khi sửa:

- Tách logic nghiệp vụ khỏi network/file I/O.
- Bổ sung test cho trường hợp đạt, không đạt, dữ liệu thiếu/sai, timeout và upstream failure.
- Cập nhật tài liệu hoặc contract nếu thay đổi API, response, audit hoặc cấu hình.
- Giữ PR tập trung vào một mục đích; không refactor diện rộng không liên quan.

Trước khi hoàn thành:

- Chạy `pytest`.
- Kiểm tra không có secret trong diff, log hoặc test fixture.
- Kiểm tra các nhánh lỗi vẫn không thể dẫn tới approve.
- Kiểm tra audit và phân biệt rõ evaluate với apply.

## 5. Tiêu chí không được merge

Không merge nếu còn một trong các tình trạng sau:

- Có khả năng approve khi policy hoặc dependency không xác định.
- AI có thể thay đổi quyết định nghiệp vụ.
- Secret hoặc dữ liệu nhạy cảm bị lộ.
- Logic mới không có test phù hợp.
- Side effect xảy ra trong dry-run.
- Có code chết hoặc abstraction chỉ để phục vụ nhu cầu chưa tồn tại.
- Vi phạm Blocker trong [docs/CODE_REVIEW_STANDARD.md](docs/CODE_REVIEW_STANDARD.md).
