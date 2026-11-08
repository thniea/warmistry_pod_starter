# Warmistry POD - Batch Routing Audit (MVP an toàn)

## Đã triển khai

- Trang /routing/audit/ kiểm tra tối đa 100 đơn Shopify Staging gần nhất.
- Tổng hợp trạng thái Shopify, snapshot, quyền Fulfillment Orders, điều kiện chặn,
  và mapping của Printify, Dreamship, Printway cho từng SKU/variant.
- Trang chi tiết đơn cho thấy mapping đã lưu dù chưa chọn nhà in hoặc mapping đã tắt.
- CSV không có thông tin khách, token, địa chỉ, tracking hay link file thiết kế.
- Audit chỉ đọc SQLite, không gọi API và không tạo đơn gửi nhà in.

## Chạy kiểm thử hàng loạt (Windows / PyCharm)

Mở Terminal trong thư mục có manage.py sau khi Pull mã nguồn mới:

    python manage.py check
    python manage.py makemigrations --check --dry-run
    python manage.py test routing --verbosity 2
    python manage.py audit_routing_readiness --limit 100 --csv routing_audit.csv
    python manage.py runserver

Không cần chạy migrate cho gói này vì không sửa model. Đăng nhập nhân viên
và mở http://127.0.0.1:8000/routing/audit/ để xem toàn bộ báo cáo.

## Giới hạn & an toàn

- Đơn #WIT1099 đã FULFILLED có 1 fulfillment và 1 tracking: chặn chuyển xưởng.
- Shopify UNFULFILLED không chứng minh Teeinblue chưa gửi lệnh sản xuất.
- Quyền Fulfillment Orders UNAVAILABLE là thiếu thông tin, không có nghĩa chưa gửi.
- Mapping được đánh dấu xác minh vẫn chưa đủ chứng minh file đạt chuẩn print-ready.
- can_send luôn False. Không có provider adapter ghi thật hoặc email/tracking thật.
- Hãy dùng dữ liệu tổng hợp trong automated tests; không thử tạo đơn thật.

Khi trạng thái mapping Printify của SKU 16301 vẫn inactive, trang audit sẽ
nêu rõ "Không hoạt động" mà không bắt bạn tạo mapping lặp lại.

## Điều chỉnh phân loại an toàn

Những đơn Shopify Staging ghi nhận FULFILLED hoặc PARTIALLY_FULFILLED
được phân loại riêng dù không có snapshot. Không tự suy diễn rằng
"chưa có snapshot" nghĩa là đơn vẫn chưa được xử lý. Bảng và CSV
hiển thị hai giá trị Fulfillment khác nhau: bản staging và snapshot.
Nếu có bất đồng, hệ thống không cho ghi xác nhận "chưa gửi nhà in"
cho đơn mà staging đã đánh dấu Fulfilled.

