# Warmistry POD: Synthetic Payload Preview

Mục tiêu: kiểm thử việc gộp dòng hàng theo nhà in dựa trên dữ liệu demo
mà không gọi API, không gửi đơn và không xuất thông tin cá nhân.

Đây là cấu trúc dữ liệu nội bộ. KHÔNG PHẢI payload API hợp lệ của
Printify, Dreamship hoặc Printway.

## Giao diện trên máy

Đăng nhập tài khoản Django staff và mở:

    http://127.0.0.1:8000/routing/demo-payload/

Hệ thống sẽ đọc DEMO-ROUTE-001 từ SQLite, không đổi bất cứ bản ghi nào.
Nếu chưa có đơn demo, chạy:

    python manage.py demo_full_flow

Không thêm --run: lệnh --run tạo Fulfillment/tracking/email mô phỏng trong
SQLite và không cần thiết để xem trước payload.

## Dùng Terminal

    python manage.py preview_demo_payload --order DEMO-ROUTE-001

Để xuất JSON không có dữ liệu khách (đã tạo thư mục .local-reports):

    python manage.py preview_demo_payload --output .local-reports/demo_payload.json

Dữ liệu xuất gồm SKU demo, mã catalog demo, variant demo, vùng in,
số lượng và nhóm nhà in. Không có tên/email/địa chỉ, URL thiết kế,
tracking hoặc token. Không có HTTP request, dù đã chạy --run trước đó.

## An toàn và tính hợp lệ

- Chỉ áp dụng CustomerOrder bắt đầu bằng DEMO-ROUTE-, không có
  Shopify Order GID và financial_status = SIMULATED_PAID.
- Mapping đích phải hoạt động, được đánh dấu xác minh và phù hợp năng lực
  xưởng. Nhân viên phải kiểm tra gốc demo khác nhà in thay thế.
- Nếu chọn Printify thì yêu cầu Print Provider ID hợp lệ.
- Không xác nhận rằng mã demo tồn tại trong catalog thật.
- Không dùng đơn #WIT1099 hoặc các đơn Shopify thật để thử gửi.
- Không có nút Send, không có cơ chế chuyển tiếp payload này sang API.
- dispatch_authorized luôn false. Không lưu vào database.

Bước tiếp theo sau gói này là nghiên cứu provider adapter theo hợp đồng
API thực tế, kiểm định file in và xác nhận hủy đơn tại nhà in gốc trước
khi phát triển chức năng ghi thật.
