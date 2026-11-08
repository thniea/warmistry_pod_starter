# Giai đoạn kế tiếp: Kiểm thử với đơn Shopify đang chờ Fulfillment

Mục tiêu: chuyển từ việc chỉ xem đơn đã giao `#WIT1001` sang hàng chờ xử lý các đơn **PAID + UNFULFILLED**; trước khi đổi nhà in phải xác minh đơn đã được gửi sản xuất trong Teeinblue/nhà in gốc hay chưa.

**Cảnh báo:** `UNFULFILLED` chỉ có nghĩa là chưa được ghi nhận Fulfilled ở Shopify, **không chứng minh đơn chưa gửi nhà in**. Dashboard chỉ hiển thị **ứng viên kiểm tra**, không tự gửi sản xuất.

## Làm một lượt trên PyCharm (Windows PowerShell)

**Bước 1 – Đồng bộ code**: GitHub Desktop → Fetch origin → Pull origin.

**Bước 2 – Kiểm tra mã nguồn**:

```powershell
python manage.py check
python manage.py test routing
```

Bản cập nhật này không tạo bảng database mới, không cần `migrate` nếu Phase 2B trước đó đã chạy migrate thành công.

**Bước 3 – Nhập các đơn gần đây từ Shopify vào Staging**:

```powershell
python manage.py sync_shopify_recent --limit 100
python manage.py sync_shopify_recent --limit 100 --save
```

Chạy lệnh không có `--save` trước để kiểm tra. `--save` chỉ lưu Shopify Order GID, trạng thái, dòng sản phẩm, mã SKU và URL thiết kế Teeinblue từ line properties; không lấy tên/email/địa chỉ khách và không tự tạo `CustomerOrder` hay `FulfillmentOrder` chính.

**Bước 4 – Đối chiếu trạng thái mới nhất với Shopify**:

```powershell
python manage.py refresh_shopify_review_queue --limit 20
python manage.py refresh_shopify_review_queue --limit 20 --save
```

Hệ thống chỉ gọi Shopify cho các đơn đang có trạng thái `PAID/UNFULFILLED` trong Staging; sẽ cập nhật lại nếu Shopify đã chuyển sang `FULFILLED`, có tracking, hoặc không còn đủ điều kiện kiểm tra. Nếu có lỗi API thì không ghi trạng thái cho đơn lỗi. `--limit` chỉ từ 1 đến 30.

**Bước 5 – Mở giao diện**:

```powershell
python manage.py runserver
```

Đăng nhập Django Admin rồi mở: `http://127.0.0.1:8000/routing/`.

- Phần **Hàng chờ kiểm tra — Shopify PAID/UNFULFILLED** liệt kê những đơn chưa Fulfilled, **không phải đơn đã đủ điều kiện đổi nhà in**.
- Nhấn **Đối soát và xác minh** vào đơn cần xử lý. Kiểm tra snapshot trạng thái mới nhất. Nếu thiếu snapshot, chạy `python manage.py inspect_shopify_fulfillment --order <MÃ_ĐƠN> --save`.
- Nhân viên phải đối chiếu **trong Teeinblue/nhà in gốc**: sản phẩm/nhà in ban đầu, đã bấm gửi chưa, đã sản xuất chưa, đã hủy thành công chưa. Chỉ sau khi kiểm tra mới chọn trạng thái tương ứng rồi **Lưu xác minh của nhân viên (không gửi đơn)**.
- Không sử dụng `#WIT1001` để đổi nhà in: nó đã `FULFILLED`.
- Không cần tạo một đơn mua hàng thật mới để test tính năng đọc/kiểm tra.

## Còn thiếu để có nút Send thật

- Kết nối API tạo đơn ở từng nhà in: Dreamship/Printify/Printway.
- Product Base/SKU/variant/print area tương thích, file in kiểm định; SKU Teeinblue không mặc nhiên là SKU Dreamship.
- Đối soát đã-hủy nhà in cũ, cơ chế idempotency để tránh tạo hai đơn khi có lỗi mạng.
- Đọc tracking thực từ nhà in, cập nhật Shopify và gửi email theo event có kiểm soát trùng.

Shopify `FulfillmentOrder.requestStatus` có thể bổ trợ bước kiểm tra nếu app có scope phù hợp; khi API trả `UNAVAILABLE`, phải xem là *chưa có dữ liệu* chứ không phải chưa gửi.

Định nghĩa trạng thái Shopify: https://shopify.dev/docs/api/admin-graphql/latest/enums/OrderDisplayFulfillmentStatus

Quyền Fulfillment Order: https://shopify.dev/docs/api/admin-graphql/latest/objects/FulfillmentOrder
