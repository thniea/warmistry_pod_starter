# Warmistry POD — Shopify làm nguồn dữ liệu chính (Phase 2B)

## Quy trình nghiệp vụ được xác nhận

- **Shopify** cung cấp Order/Line Item, thanh toán, trạng thái Fulfillment và tracking đã công bố.
- Các thuộc tính `_tib_fulfilled_sku`, `_customization_id`, `_tib_design_link_1` trong Shopify hỗ trợ đối chiếu Teeinblue và file in.
- **Nhà in gốc** đã được chọn khi đăng sản phẩm theo Product Base tại Teeinblue. Shopify có thể phản ánh một số FulfillmentOrder/fulfillment service location, nhưng **không nhất thiết phản ánh nhà in thực tế Teeinblue đã gửi yêu cầu sản xuất**.
- Vì vậy, đối với từng dòng hàng: **nhân viên kiểm tra nhà in gốc thực tế** trong Teeinblue / trang Printify / Dreamship / Printway, ghi lại trạng thái và căn cứ, rồi mới xử lý tiếp.
- Nếu đơn đã gửi nhà in gốc: phải xác minh **hủy/dừng thành công** trước khi đổi. Trạng thái `UNFULFILLED` không được sử dụng làm bằng chứng an toàn duy nhất.
- Giao diện hiện tại là **đối chiếu và lưu xác nhận**. Chưa bật gửi đơn thật; vẫn cần hoàn thiện adapter và cơ chế chống gửi trùng.

## Thao tác dành cho nhóm trên Windows

**1. Cập nhật mã nguồn và database** (GitHub Desktop: Fetch origin → Pull origin):

```powershell
Copy-Item .\db.sqlite3 .\db_backup_before_shopify_review.sqlite3
python manage.py migrate
python manage.py check
python manage.py test routing
```

**2. Đồng bộ các đơn gần đây từ Shopify về Staging** (không truy vấn thông tin cá nhân):

```powershell
python manage.py sync_shopify_recent --limit 20
python manage.py sync_shopify_recent --limit 20 --save
```

**3. Kiểm tra trạng thái Fulfillment của một đơn**:

```powershell
python manage.py inspect_shopify_fulfillment --order WIT1001
python manage.py inspect_shopify_fulfillment --order WIT1001 --save
```

Đơn `#WIT1001` đã giao, nên được sử dụng **chỉ để xác nhận hệ thống đọc được trạng thái và ngăn gửi trùng**. Không dùng nó để gửi nhà in khác.

Lệnh trên:
- Lấy `displayFinancialStatus` và `displayFulfillmentStatus` từ Order.
- Đếm bản ghi Fulfillment và tracking trong Shopify.
- Cố gắng đọc `fulfillmentOrders.status`, `requestStatus`, `assignedLocation.name`. Nếu app thiếu quyền, in `UNAVAILABLE` chứ không giả định đơn chưa gửi.
- Không lấy/in tên, email, số điện thoại, địa chỉ hay mã tracking của khách.
- `--save` **chỉ lưu trạng thái và số đếm vào bảng ShopifyFulfillmentSnapshot của Django**, không ghi ngược Shopify.

**4. Kiểm tra giao diện**:

```powershell
python manage.py runserver
```

Mở `http://127.0.0.1:8000/routing/` → phần **Shopify Staging** → bấm mã đơn (ví dụ `#WIT1001`).

Ở trang chi tiết:
- Xem thông tin Fulfillment Shopify đã kiểm tra (nếu có snapshot).
- Với từng dòng, chọn **nhà in gốc**, **nhà in thay thế**, trạng thái **chưa gửi / hủy đã xác nhận / đã gửi / đang sản xuất / không rõ**.
- Ghi căn cứ: ví dụ **“Đã kiểm tra đơn trên Teeinblue và bảng đơn Printify, không có lệnh sản xuất”**. Không đưa thông tin khách hàng hoặc API Key vào phần ghi chú.
- Tích ô **đã trực tiếp kiểm tra** và bấm **Lưu xác minh của nhân viên**. Đây không phải nút Send.
- Những trạng thái tích cực (chưa gửi / đã hủy) chỉ được lưu khi snapshot Shopify mới dưới 30 phút, PAID, chưa có Fulfillment/tracking; nếu Shopify ghi nhận Fulfillment Order request `SUBMITTED`/`ACCEPTED`, lựa chọn *chưa gửi* bị chặn.
- Mọi lần lưu tạo **bản ghi mới**, không ghi đè chứng cứ cũ.

## Quyền Shopify cần kiểm tra

Ứng dụng đã có `read_orders`. Để truy xuất thêm các Fulfillment Order, Shopify yêu cầu quyền cụ thể:
- `read_merchant_managed_fulfillment_orders` (các fulfillment order ở location do merchant quản lý)
- `read_third_party_fulfillment_orders` (đơn ở location của dịch vụ bên thứ ba)
- `read_assigned_fulfillment_orders` dành cho fulfillment service app đọc các đơn gán cho chính dịch vụ đó, **không phải quyền tự động để quản lý nhà in khác**.

Chỉ xin thêm quyền thực sự cần thiết từ Shopify Dev Dashboard, phát hành version và phê duyệt lại quyền theo quy trình Shopify.

**Khi không có quyền đọc FulfillmentOrder**: lệnh vẫn báo trạng thái tổng thể và tracking với `read_orders`, nhưng hiển thị `UNAVAILABLE`. Shopify có thể trả về tập con khi scope không đầy đủ. **Không diễn giải 0 Fulfillment Orders hoặc `UNSUBMITTED` là Teeinblue chưa gửi sản xuất.**

Tài liệu Shopify:
- https://shopify.dev/docs/api/admin-graphql/2026-10/objects/Order
- https://shopify.dev/docs/api/admin-graphql/latest/objects/FulfillmentOrder
- https://shopify.dev/docs/api/admin-graphql/latest/enums/FulfillmentOrderRequestStatus
- https://shopify.dev/docs/api/admin-graphql/latest/objects/Fulfillment

## Quy tắc nhóm phải thống nhất với nhân viên

1. Mỗi đơn/dòng có một người **phụ trách gửi Fulfillment**. Không để nhân viên vừa Send trong Teeinblue vừa Send trong Django cùng lúc.
2. Trước khi đổi xưởng, kiểm tra ít nhất hai nơi: Shopify và nơi thực sự gửi sản xuất (Teeinblue hoặc nhà in).
3. Nếu đã gửi: chỉ tiếp tục sau khi nhà in gốc xác nhận hủy/dừng; ghi mã bằng chứng không chứa PII.
4. Khi chưa rõ trạng thái, đánh dấu **UNKNOWN / Đã gửi / Đang sản xuất** và không được chuyển tự động.
5. Nhân viên phải kiểm tra mapping SKU/biến thể/vùng in của xưởng mới. Thiết kế Teeinblue preview không đồng nghĩa đã đạt chuẩn file in.
6. Tính năng gửi thật trong tương lai phải kiểm tra snapshot mới, xác minh gần nhất, chống gửi trùng, và xác nhận trạng thái ở nhà in. Nhật ký nhân viên **không đủ** để thay thế quy trình gửi đơn an toàn về mặt kỹ thuật.

## Giới hạn hiện tại

- Shopify Staging chưa phải các bảng `CustomerOrder`/`OrderItem` chính thức. Đây là nguồn đơn khách để đối soát và kiểm tra an toàn; **không tự đưa các đơn đã giao vào tuyến sản xuất**.
- Không tự đổi nhà in gốc của tất cả sản phẩm: chỉ ghi nhận lựa chọn theo đơn.
- Chưa tạo đơn thật qua API Dreamship/Printify/Printway, chưa có webhook tracking thật hay email tự động.
- Không thay đổi webhook Dreamship → Teeinblue đang hoạt động.
