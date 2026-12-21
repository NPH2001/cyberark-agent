# Ứng dụng giải pháp AI tự động kiểm tra và phê duyệt yêu cầu truy cập từ CyberArk

## A.  luồng lấy dữ liệu

### 1. Thực hiện lấy dữ liệu trực tiếp từ CyberArk

## B. Quy tắc kiểm tra

1. **Kiểm tra điều kiện request**

   Xác minh thời gian, trạng thái Pending và các điều kiện chính sách (thời gian).

   Xác định safe ngoại lệ không được request.

2. **Phân tích lý do**

   Nhận diện công việc còn chung chung, chưa nói rõ lỗi gì và thao tác nào cần Root.

3. **Đối chiếu công việc trên IT Support**

   Làm golive theo change #123456, so sánh thời gian đặc quyền trên Start date hoặc Due date.
   ví dụ: làm golive theo change 123456 so sánh thời gian đặc quyền trên Scheduled Start hoặc Scheduled End  trên itsupport là 8-10h, nhưng trên PSM portal 8-9h hoặc 8h-10h thì oke, nhiều hơn thì ko oke

4. **Đưa ra quyết định**

   - **Không đạt:** Chuyển cho người có thẩm quyền xem xét.
   - **Đạt:** Auto Approve.

5. **Thực hiện và ghi nhận**

   Quản lý trên hệ thống website.
