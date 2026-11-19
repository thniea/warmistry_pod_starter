# WARMISTRY · Kết quả kiểm thử 19/11/2026

Django system check và kiểm tra lệch migration đều đạt. Bộ test chạy trên SQLite cô lập có **294/294 đạt**, gồm 287 test hiện có và 7 test coursework. Luồng qua Django test client trên SQLite riêng hoàn tất **1 đơn, 3 dòng, 2 lượt dispatch, 2 tracking, 2 EmailLog Simulated**. Email backend mock được dùng để kiểm logic SMTP.

| Mã | Kết quả | Bằng chứng / điều kiện còn lại |
|---|---|---|
| TC01 | BLOCKED | Chờ campaign Teeinblue trên Dev Store |
| TC02 | BLOCKED | Chờ Dev Store và test gateway |
| TC03 | PASS cục bộ | Request đã ký, tạo staging Order/Line |
| TC04 | PASS cục bộ | Event ID lặp, staging/import không tăng số bản ghi |
| TC05 | PASS fixture | WAITING_DESIGN → READY, import bị chặn khi thiếu file |
| TC06 | PASS fixture | 3 dòng, 2 fulfillment, phân nhóm 2 + 1 |
| TC07 | PASS fixture | Tham chiếu file sai dòng bị từ chối; SKU chưa map báo riêng |
| TC08 | PASS fixture | Loại xưởng không Active, C thay A, hết lựa chọn báo lỗi |
| TC09 | PASS fixture | Duyệt và đổi xưởng trước gửi, lý do bắt buộc, có audit |
| TC10 | PASS fixture | Dispatch lặp bị chặn, giữ đúng 2 lượt theo 2 xưởng |
| TC11 | PASS fixture | Xưởng A chỉ thấy đơn A |
| TC12 | PASS fixture | Xưởng A nhận và sản xuất, POST đơn B trả 404 |
| TC13 | PASS fixture | A SIM-UAT-1001, B SIM-UAT-1002 |
| TC14 | PASS fixture | Tracking sai bị chặn ở SIM_PRODUCED |
| TC15 | PARTIAL | EmailLog Simulated và SMTP mock Sent đã đạt. Hộp thư thật chờ xác nhận |
| TC16 | PASS mock | Allowlist chặn và SMTP từ chối. Retry thành công một lần trong mock |
| TC17 | PASS chặn | Chặn đổi/gửi lại sau dispatch. Luồng hủy và phân bổ lại còn thiếu |
| TC18 | PASS cục bộ | HMAC sai trả 401, đơn không test bị bỏ qua |
| TC19 | PASS cục bộ | Staff bị từ chối trên cổng xưởng, xưởng khác nhận 404, POST thiếu CSRF bị chặn |
| TC20 | PASS fixture | Chạy offline với JSON và 5 xưởng |
| TC21 | PASS fixture | Tìm kiếm UAT-001 và dashboard đọc từ SQLite |
| TC22 | BLOCKED | Chưa có 2–3 người kiểm thử đại diện |

## KPI và checklist UAT người dùng

Một lượt kiểm tra qua Django test client đo 8 lần GET trang, dao động **9,5–224,9 ms** trong môi trường local. Đây là thời gian request của một fixture và bao gồm lượt đầu khởi tạo template, chưa đo trên HTTPS hoặc tải đồng thời. Trong mẫu duy nhất, tracking đạt 2/2 và EmailLog mô phỏng đạt 2/2. BO01–BO08 còn cần số liệu thực địa để so sánh đúng ngưỡng BRD, bao gồm thời gian thao tác, tỷ lệ sử dụng, hài lòng, độ đầy đủ dữ liệu, độ chính xác đề xuất và gửi thư thật.

- [ ] Staff tìm UAT-001, phân biệt WAITING_DESIGN và READY rồi import. Ghi thời gian và lỗi quan sát.
- [ ] Staff mở đúng ba file, duyệt A/A/B, thử gửi hai lần và so audit. Ghi thời gian thao tác.
- [ ] Xưởng A/B đăng nhập, kiểm thông tin đúng phạm vi, nhập sai rồi đúng tracking. Ghi điểm dễ dùng 1–5.
- [ ] Nếu có Dev Store và SMTP, thực hiện test checkout và đối chiếu hai thư ở hộp thư được phép.
