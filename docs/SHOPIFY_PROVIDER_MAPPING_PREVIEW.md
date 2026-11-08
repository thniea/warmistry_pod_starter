# Warmistry POD – Giai đoạn Ánh xạ Product Base / SKU / Biến thể giữa các nhà in

## Mục đích

Shopify là nguồn Order/Line Item và thuộc tính cá nhân hoá Teeinblue. Khi Teeinblue đã chọn nhà in ban đầu tại Product Base, nhân viên chỉ xác nhận lại trạng thái và chọn nhà in thay thế **cho từng đơn**, không sửa Product Base chung.

Django **không phân loại theo tên Marketing/Collections** và **không tự suy đoán chất liệu sản phẩm**. Mỗi mapping được tra cứu qua tổ hợp:

```
TEEINBLUE_FULFILLED_SKU + SHOPIFY_VARIANT_TITLE + TARGET_PROVIDER
        → CATALOG_ITEM_ID + PROVIDER_VARIANT_ID + PRINT_AREA_KEY
```

Mapping chỉ được coi là ứng viên phù hợp khi `is_active=True` và `is_verified=True`, nhưng **chưa cho phép gửi thật**.

**Quan trọng cho #WIT1175:** Teeinblue cho biết POD service hiện tại là **Dreamship**, sản phẩm **Heart Glass Ornament**, biến thể **Heart Glass / Glass / 3x3**, fulfilled SKU **16301**. Nhân viên đã ghi Dreamship → Printway, trạng thái Ready / chưa Send. **Không dùng Dreamship Heart Ceramic Ornament hoặc mã catalog Ceramic để thay cho sản phẩm Glass**. Đây là một đơn Shopify thật, không tạo lệnh sản xuất trên nó khi kiểm thử.

## Các bước cài đặt sau khi code được merge lên main

1. Trong GitHub Desktop → Fetch origin → Pull origin.
2. Sao lưu và migration:
   ```powershell
   Copy-Item .\db.sqlite3 .\db_backup_before_variant_mapping.sqlite3
   python manage.py migrate
   python manage.py check
   python manage.py test routing
   ```
3. Đồng bộ lại Shopify để lấy `variantTitle` và SKU tại thời điểm đặt (lệnh mặc định chỉ xem trước):
   ```powershell
   python manage.py sync_shopify_recent --limit 100
   python manage.py sync_shopify_recent --limit 100 --save
   ```
4. Kiểm tra trạng thái Shopify mới nhất của đơn cần rà soát:
   ```powershell
   python manage.py inspect_shopify_fulfillment --order WIT1175 --save
   ```
5. Mở `http://127.0.0.1:8000/routing/` → Shopify Staging → `#WIT1175`. Trong trang đơn sẽ có **Xem trước ánh xạ SKU/Variant và nhà in thay thế**.

Nếu snapshot Shopify được lưu lại, bạn **phải xác nhận lại trạng thái nhà in tại Teeinblue/nhà in gốc trước khi ghi nhận** vì xác nhận cũ gắn với snapshot cũ. Không chọn “Chưa gửi” nếu đơn thực tế đã Send.

### Cách tạo mapping tái sử dụng

Khi nút Xem trước hiện `Chưa có mapping phù hợp`, bấm **Tạo mapping cho SKU + biến thể này trong Django Admin** rồi điền:
- SKU nguồn: từ Shopify `_tib_fulfilled_sku`
- Biến thể nguồn: `variantTitle` Shopify tại lúc mua, phải khớp chính xác (bao gồm chất liệu/kích thước)
- Nhà in đích: ví dụ **Printway** nếu nhân viên đã chọn
- Catalog Item ID, Variant ID, Print Area Key: **chỉ dùng mã thật sau khi kiểm tra trong tài liệu hoặc bảng Catalog của nhà in đích**, không sử dụng mã Ceramic Dreamship hay mã demo.
- `is_verified`: **để FALSE** cho đến khi xác minh đủ chất liệu, kích thước, vùng in, file in và khả năng nhận đơn.
- `is_default`: FALSE cho nhà in thay thế; nhà in mặc định của Product Base vẫn là nhà in gốc trong Teeinblue.

Một mapping đã được xác minh cho cặp SKU và biến thể tương ứng sẽ tự được tra cứu khi các đơn khác dùng đúng SKU/Variant và chọn cùng provider; không cần tạo mapping cho từng Order ID.

### Tình trạng chức năng

- ✅ Đọc `variantTitle` và `sku` Shopify và lưu vào `ShopifyLineStaging`.
- ✅ Tự tra mapping theo SKU nguồn + biến thể đã mua + provider mục tiêu.
- ✅ Báo rõ thiếu mapping, mapping chưa được xác minh, thiếu file thiết kế, đơn Fulfilled, snapshot cũ.
- ✅ Có liên kết tạo mapping tại Django Admin, không lưu thông tin PII trong mapping.
- ❌ Chưa kiểm chứng thông số vật lý của Printway; cần đối chiếu API/catalog thật.
- ❌ Chưa tự tải và kiểm định file in Teeinblue.
- ❌ Chưa gửi API tạo đơn ở Printway/Dreamship/Printify, chưa cập nhật tracking/email thật.

### Vì sao chưa bấm Send thật?

Trong thực tế Shopify `UNFULFILLED` và Teeinblue `Ready` được hiển thị riêng; cần kiểm tra trạng thái cập nhật nhất. Đồng thời, SKU nguồn `16301` KHÔNG phải mã catalog Printway, và yêu cầu sản xuất có thể khác về chất liệu, kích thước, in một/hai mặt. Không được chuyển xưởng với mapping chỉ dựa vào từ `Ornament`.

Bước tiếp theo sau khi mapping hợp lệ là hoàn thiện **Printway API adapter** (các endpoint tạo đơn, theo dõi, hủy, idempotency được xác nhận trên tài khoản Warmistry) và thực hiện test an toàn qua dữ liệu giả, trước khi mở Send thật.

Tài liệu Shopify: https://shopify.dev/docs/api/admin-graphql/2026-10/objects/LineItem

Tài liệu Teeinblue: https://support.teeinblue.com/en/article/send-orders-to-fulfillment-providers-zqp1s0/
