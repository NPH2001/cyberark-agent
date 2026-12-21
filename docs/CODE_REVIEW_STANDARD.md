# Quy chuẩn review hệ thống: SOLID, DRY, KISS, YAGNI

## 1. Mục đích và phạm vi

Tài liệu này là tiêu chí chung để tác giả tự kiểm tra trước khi tạo PR và để reviewer đánh giá PR. Áp dụng cho mọi thay đổi code (logic nghiệp vụ, tích hợp API, cấu hình, test).

**Nguyên tắc chung:** các nguyên tắc dưới đây là *kim chỉ nam*, không phải luật cứng. Khi hai nguyên tắc xung đột (ví dụ DRY vs KISS), ưu tiên **KISS và YAGNI**, vì code đơn giản dễ sửa hơn code "đúng sách" nhưng phức tạp.

## 2. Mức độ nghiêm trọng của nhận xét

| Mức | Ý nghĩa | Hành động |
|---|---|---|
| **Blocker** | Vi phạm gây lỗi, rủi ro bảo mật, hoặc phá vỡ kiến trúc | Phải sửa trước khi merge |
| **Major** | Vi phạm rõ ràng làm khó bảo trì/mở rộng | Nên sửa; nếu hoãn phải tạo ticket |
| **Minor** | Cải thiện nhỏ về cấu trúc, đặt tên | Tác giả tự quyết |
| **Nit** | Sở thích cá nhân, style | Không chặn merge |

---

## 3. SOLID

### S – Single Responsibility (Đơn trách nhiệm)
Mỗi class/module/hàm chỉ có **một lý do để thay đổi**.

**Dấu hiệu vi phạm**
- Class vừa gọi API, vừa parse dữ liệu, vừa ghi log, vừa quyết định nghiệp vụ.
- Tên chứa "And", "Manager", "Helper", "Utils" chung chung.
- Hàm dài hơn ~40 dòng hoặc cần comment chia "phần 1, phần 2".
- Một thay đổi yêu cầu nhỏ phải sửa nhiều chỗ không liên quan trong cùng file.

**Checklist**
- [ ] Mô tả được trách nhiệm của class/hàm trong **một câu** không có chữ "và".
- [ ] Logic nghiệp vụ tách khỏi I/O (HTTP, DB, file, UI).
- [ ] Hàm không vừa tính toán vừa có side effect ẩn.

### O – Open/Closed (Đóng/Mở)
Mở để mở rộng, đóng để sửa đổi: thêm hành vi mới **không cần sửa** code đã chạy ổn.

**Dấu hiệu vi phạm**
- Chuỗi `if/elif/switch` theo "loại" lặp ở nhiều nơi; mỗi loại mới lại phải sửa tất cả.
- Hard-code danh sách loại request, loại policy, loại tài khoản.

**Checklist**
- [ ] Thêm một loại/chiến lược mới chỉ cần thêm code mới (strategy, registry, config), không sửa luồng chính.
- [ ] Không áp dụng sớm: chỉ trừu tượng hoá khi đã có **từ 2–3 biến thể thực tế** (xem YAGNI).

### L – Liskov Substitution (Thay thế)
Lớp con/implementation phải thay được lớp cha/interface mà không làm sai hành vi.

**Dấu hiệu vi phạm**
- Override ném `NotImplemented`/exception cho method mà lớp cha hỗ trợ.
- Implementation siết chặt điều kiện đầu vào hoặc nới lỏng kết quả trả về so với hợp đồng.
- Caller phải kiểm tra kiểu cụ thể (`isinstance`, `instanceof`) trước khi gọi.

**Checklist**
- [ ] Mọi implementation tuân thủ cùng hợp đồng (input, output, exception, side effect).
- [ ] Mock/fake dùng trong test cư xử đúng như implementation thật.

### I – Interface Segregation (Tách interface)
Client không bị ép phụ thuộc vào method nó không dùng.

**Dấu hiệu vi phạm**
- Interface "béo" với nhiều method, implementation phải để trống hoặc ném lỗi.
- Hàm nhận cả object lớn chỉ để dùng 1–2 field.

**Checklist**
- [ ] Interface nhỏ, tập trung theo vai trò sử dụng.
- [ ] Tham số truyền vào chỉ chứa những gì hàm thực sự cần.

### D – Dependency Inversion (Đảo ngược phụ thuộc)
Module cấp cao phụ thuộc vào **abstraction**, không phụ thuộc trực tiếp vào chi tiết cấp thấp.

**Dấu hiệu vi phạm**
- Logic nghiệp vụ tự `new`/khởi tạo HTTP client, DB connection, LLM client bên trong.
- Không thể unit test mà không gọi dịch vụ thật.
- Đọc biến môi trường/config rải rác trong logic nghiệp vụ.

**Checklist**
- [ ] Dependency được **inject** (constructor/tham số), không tạo cứng trong logic.
- [ ] Tích hợp bên ngoài (CyberArk, LLM, DB, queue) nằm sau một adapter/interface.
- [ ] Test được logic chính bằng fake/mock, không cần mạng.

---

## 4. DRY – Don't Repeat Yourself

Mỗi **tri thức/quy tắc nghiệp vụ** chỉ có một nơi biểu diễn duy nhất.

**Dấu hiệu vi phạm**
- Copy-paste khối code, chỉ đổi vài giá trị.
- Cùng một quy tắc (validate, ánh xạ trạng thái, hằng số, regex) xuất hiện ở nhiều file.
- Sửa một bug phải sửa nhiều nơi.

**Checklist**
- [ ] Hằng số, magic string/number được đặt tên và khai báo một chỗ.
- [ ] Quy tắc nghiệp vụ lặp ≥ 3 lần đã được gom lại.
- [ ] Test không lặp lại setup dài; dùng fixture/helper.

**Lưu ý – DRY không phải là "gộp mọi thứ giống nhau"**
- Hai đoạn code *giống nhau tình cờ* nhưng thay đổi vì lý do khác nhau thì **để riêng**. Gộp sai làm tạo coupling và cờ `if` rối rắm.
- Quy tắc "Rule of Three": lặp lần 1–2 chấp nhận được, đến lần 3 mới refactor.
- Không tạo abstraction với quá nhiều tham số/cờ boolean chỉ để gộp code.

---

## 5. KISS – Keep It Simple, Stupid

Chọn giải pháp **đơn giản nhất đáp ứng yêu cầu hiện tại**.

**Dấu hiệu vi phạm**
- Dùng design pattern/framework/metaprogramming cho bài toán đơn giản.
- Nhiều tầng gián tiếp chỉ để gọi một hàm.
- Lồng if/for sâu quá 3 cấp; hàm có nhiều hơn ~4–5 tham số.
- Code "thông minh" cần người đọc giải mã (one-liner khó hiểu, trick ngôn ngữ).
- Cyclomatic complexity cao (gợi ý ngưỡng: > 10 cần xem xét).

**Checklist**
- [ ] Người mới đọc hiểu luồng chính trong vài phút, không cần hỏi tác giả.
- [ ] Dùng early return/guard clause thay vì lồng sâu.
- [ ] Tên biến/hàm tự giải thích; comment giải thích **vì sao**, không lặp lại **cái gì**.
- [ ] Ưu tiên thư viện chuẩn/đã có trong dự án trước khi tự viết.

---

## 6. YAGNI – You Aren't Gonna Need It

Không xây tính năng/khả năng mở rộng cho nhu cầu **chưa có thật**.

**Dấu hiệu vi phạm**
- Tham số, field, config, class "để sau này dùng" nhưng hiện chưa ai gọi.
- Interface/abstract class chỉ có **một** implementation và không có kế hoạch cụ thể.
- Code chết, đoạn bị comment-out, flag không bao giờ bật.
- Hệ thống plugin/cấu hình hoá cho thứ chưa từng thay đổi.

**Checklist**
- [ ] Mọi dòng code mới đều phục vụ một yêu cầu/ticket cụ thể trong PR này.
- [ ] Không có code chết hoặc tham số không được dùng.
- [ ] Mở rộng để dành cho tương lai được ghi ở ticket/backlog, không code trước.

**Ngoại lệ hợp lý:** ranh giới kiến trúc khó đổi về sau (hợp đồng API công khai, schema DB, định dạng audit log, ranh giới bảo mật) có thể cân nhắc trước, nhưng phải nêu lý do trong PR.

---

## 7. Cân bằng giữa các nguyên tắc

| Xung đột | Hướng xử lý |
|---|---|
| DRY vs KISS | Chấp nhận lặp nhỏ nếu gộp làm code khó đọc hơn |
| SOLID (O/D) vs YAGNI | Chỉ thêm abstraction khi có ≥ 2 biến thể thực tế, hoặc cần để test |
| SRP vs KISS | Không tách thành hàng chục class nhỏ khi một module gọn rõ ràng là đủ |
| DRY vs SRP | Đừng gộp code của hai trách nhiệm khác nhau chỉ vì trông giống nhau |

Câu hỏi quyết định: *"Thay đổi này có làm code dễ hiểu và dễ sửa hơn cho yêu cầu hiện tại không?"* Nếu không, đó không phải cải tiến.

---

## 8. Yêu cầu bổ sung đặc thù hệ thống (phê duyệt truy cập / AI)

Hệ thống liên quan đến phê duyệt truy cập đặc quyền, nên reviewer cần kiểm tra thêm:

- [ ] **Bảo mật:** không hard-code secret/token/credential; không log dữ liệu nhạy cảm (mật khẩu, token, nội dung bí mật).
- [ ] **Tính quyết định:** quyết định phê duyệt/từ chối có thể giải thích và truy vết (audit trail đầy đủ: ai, khi nào, vì sao).
- [ ] **Fail-safe:** khi AI/dịch vụ ngoài lỗi hoặc không chắc chắn, mặc định **không tự động phê duyệt** (fail closed) hoặc chuyển cho người duyệt.
- [ ] **Tách biệt AI khỏi nghiệp vụ:** lời gọi LLM nằm sau adapter; có thể thay model/nhà cung cấp và test bằng fake.
- [ ] **Xử lý lỗi:** timeout, retry có giới hạn, không nuốt exception im lặng.
- [ ] **Validate đầu vào** từ hệ thống ngoài (CyberArk, LLM output) trước khi dùng; không tin dữ liệu ngoài.

---

## 9. Quy trình review

**Tác giả (trước khi tạo PR)**
1. Tự review diff theo các checklist trên.
2. PR nhỏ, tập trung một mục đích (gợi ý < 400 dòng thay đổi).
3. Mô tả rõ: bối cảnh, giải pháp, lý do chọn, cách test.

**Reviewer**
1. Đọc mô tả và hiểu mục đích trước khi đọc code.
2. Ưu tiên theo thứ tự: đúng đắn & bảo mật → thiết kế (SOLID) → đơn giản (KISS/YAGNI) → trùng lặp (DRY) → style.
3. Nhận xét cụ thể, kèm lý do và gợi ý; gắn nhãn mức độ (Blocker/Major/Minor/Nit).
4. Hỏi thay vì khẳng định khi chưa chắc; phê bình code, không phê bình người.
5. Phản hồi trong vòng 1 ngày làm việc.

**Điều kiện merge**
- Không còn Blocker; Major đã sửa hoặc có ticket theo dõi.
- Test liên quan đạt; code mới có test cho logic chính.

---

## 10. Phụ lục: mẫu nhận xét

```
[Major][SRP] OrderService.process() vừa gọi API, vừa parse, vừa quyết định phê duyệt.
Đề xuất tách phần gọi API vào ApprovalClient và để process() chỉ điều phối.
Lý do: hiện không thể unit test quy tắc phê duyệt mà không gọi mạng.
```

```
[Minor][YAGNI] Tham số `retry_strategy` chưa được ai truyền giá trị khác mặc định.
Đề xuất bỏ đi, thêm lại khi có nhu cầu thực tế.
```

```
[Nit][KISS] Có thể dùng early return để giảm một cấp lồng nhau (không chặn merge).
```
