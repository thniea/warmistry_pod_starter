# Warmistry POD — Order Management Dashboard

## Mục tiêu

Trang /routing/ giờ là giao diện vận hành tập trung cho Shopify Staging
và đơn DEMO-ROUTE-*. Nhân viên không cần mở nhiều trang để xác định
nhóm đơn thiếu snapshot, đã Fulfilled hoặc đang chờ bằng chứng.

## Phạm vi dữ liệu

- Chỉ sử dụng tối đa 500 đơn Shopify Staging được đồng bộ gần nhất
  trong SQLite của Django, KHÔNG phải toàn bộ đơn Shopify.
- Số liệu KPI tính trên mẫu 500 bản ghi. Bộ lọc tìm kiếm và trạng thái
  áp dụng trong chính mẫu này, sau đó phân trang tối đa 25 đơn.
- Có thể tìm bằng mã đơn, SKU Teeinblue, SKU Shopify hoặc biến thể
  đã được ghi ở thời điểm khách đặt hàng.
- CSV xuất đúng trang đã chọn trong bộ lọc, tối đa 25 dòng đơn.
  Không xuất tên/email/địa chỉ, GID Shopify, tracking hay link file in.
- Trạng thái dữ liệu demo được đặt riêng; không được tính vào KPI Shopify.

## Nhóm tình trạng

Dashboard dùng lại classify_staging_order từ routing.audit để luôn nhất
quán với báo cáo audit hiện có. Nếu staging hoặc snapshot ghi nhận
FULFILLED, PARTIALLY_FULFILLED, fulfillment hoặc tracking thì đây là
tín hiệu chặn chuyển xưởng. Nếu snapshot thiếu/cũ, hoặc quyền
Fulfillment Orders chưa đủ, trạng thái là "cần đối chiếu", KHÔNG có
nghĩa đơn chưa được gửi xưởng.

Kết quả mapping chỉ nói số dòng có mapping đã lưu hoặc bản mapping
được nhân viên đánh dấu xác minh và có các mã bắt buộc. Không chứng
minh sản phẩm vật lý tương thích, file print-ready hay nhà in gốc đã hủy.

## Quy trình làm việc

1. Đồng bộ Shopify bằng lệnh có sẵn; không thực hiện đồng bộ từ trang.
2. Xem KPI và tìm đơn cần đối soát.
3. Truy cập trang chi tiết Shopify để kiểm tra trạng thái, ghi bằng
   chứng về nhà in gốc nếu có cơ sở.
4. Mở ma trận SKU/biến thể để kiểm tra mapping.
5. Với dữ liệu giả DEMO-ROUTE-001 mới sử dụng Payload Preview,
   Provider Adapter Preview và Fulfillment Demo Lifecycle.

Mọi chức năng dashboard là READ ONLY. Không có nút xác nhận
gửi đơn thật, không gọi provider API, Shopify writes, email hoặc tracking.
Không thay đổi Django models hoặc migrations.

## Cập nhật trên Windows

Trong GitHub Desktop: Fetch origin rồi Pull origin. Dừng Django Server
cũ bằng Ctrl+C và chạy:

    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify_and_start.ps1

Mở http://127.0.0.1:8000/routing/
Chỉ cần một script; test routing gồm các bài kiểm thử mới của
Operations Dashboard, không cần chạy migrations.
