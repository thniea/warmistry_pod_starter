# Quy trình Staff và xưởng

1. Staff mở `/routing/coursework/` và xem UAT-001 đang WAITING_DESIGN. Mở xem trước dòng hàng. Đồng bộ fixture đến muộn rồi chọn Nhập vào POD.
2. Mở file PNG từng dòng. Xác nhận đúng mã thiết kế và SKU. Duyệt xưởng đề xuất. Nếu đổi, nhập lý do và kiểm tra lịch sử.
3. Bấm Gửi các xưởng. Hai áo đến A và cốc đến B. Hệ thống ghi 2 lượt dispatch nội bộ. Staff chuyển sang xem trạng thái ở chi tiết đơn.
4. Đăng xuất và đăng nhập bằng xưởng A, nhận đơn, bắt đầu, hoàn tất sản xuất, nhập `SIM-UAT-1001`. Làm tương tự với xưởng B và `SIM-UAT-1002`.
5. Đăng nhập Staff. Đối chiếu 3 dòng, 2 fulfillment, 2 tracking, 2 EmailLog và lịch sử, sau đó đóng đơn.

Khi xưởng đã nhận lệnh gửi, phân bổ đơn đang demo được khóa. Phần đổi xưởng sau dispatch và xử lý từ chối cần một luồng hủy/chuyển lịch sử riêng. Admin có thể quản lý hồ sơ Workshop, WorkshopCapability, mapping và tài khoản trong Django Admin.

## Email

Mặc định log `Simulated`. SMTP demo tự chạy sau khi transaction tracking được ghi, nếu biến `WARMISTRY_DEMO_SMTP=1` và mailbox có trong allowlist. Chỉ cấu hình hostname, sender, user, mật khẩu và mailbox kiểm thử được nhóm kiểm soát. TLS qua port 587. `Failed` hoặc `Blocked` có nút thử lại. Nếu trạng thái `Uncertain` hoặc `Sending` kéo dài, xác minh hộp thư/SMTP log trước để tránh gửi trùng.
