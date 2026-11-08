# Warmistry POD – Ma trận ánh xạ SKU + biến thể cho nhiều đơn Shopify

## Tại sao cần ma trận?

Một SKU Teeinblue xuất hiện ở nhiều Shopify Orders. Mapping **không** được cấu hình theo Order ID vì các đơn cùng cấu hình vật lý có thể dùng chung bộ thông số nhà in. Nhiều đơn khác nhau cũng có thiết kế/địa chỉ/tiến độ riêng nên không được tự động gửi chỉ vì cùng SKU.

**Khóa logic:** `source_sku + exact Shopify variant title + provider code`.

Django **không** suy đoán từ Shopify Collection, tên sản phẩm, hay text keyword Glass/Ceramic. Không tự đồng nhất Crystal Glass, Stained Glass, Ceramic và Acrylic.

## Bước 1 – Pull code và migration

Trong GitHub Desktop → Fetch origin → Pull origin.

Django Terminal trong thư mục có `manage.py`:

```powershell
Copy-Item .\db.sqlite3 .\db_backup_before_mapping_matrix.sqlite3
python manage.py migrate
python manage.py check
python manage.py test routing
```

Migration `routing.0004_printify_print_provider_id` **chỉ thêm một trường** vào bảng hiện tại, không xóa hoặc ghi đè record cũ.

## Bước 2 – Xem bảng tổng hợp

Khởi động server nếu chưa bật:

```powershell
python manage.py runserver
```

Mở `http://127.0.0.1:8000/routing/` → bấm **Ma trận ánh xạ SKU & biến thể**.

Hoặc mở `http://127.0.0.1:8000/routing/mapping-matrix/`.

Trang chỉ cho nhân viên có `is_staff=True`, hiển thị tối đa 500 dòng Shopify Staging được đồng bộ gần nhất, nhóm theo SKU và tên biến thể đã mua. Một hàng hiển thị số đơn, số dòng, số lượng và tình trạng mapping cho Printify, Dreamship, Printway. **Không có POST, không gửi đơn hoặc email.**

Nếu chưa có đủ dòng Shopify, có thể xem trước đồng bộ rồi lưu:

```powershell
python manage.py sync_shopify_recent --limit 100
python manage.py sync_shopify_recent --limit 100 --save
```

Không cần nhập khách hàng thủ công. Staging chỉ giữ dữ liệu tối thiểu phục vụ kiểm tra, tránh đưa dữ liệu cá nhân khách lên trang.

## Trường Printify Print Provider ID là gì?

Printify có ít nhất 3 cấp danh mục:
1. `Blueprint ID`: mẫu sản phẩm, ví dụ **2769 – Glass Ornament, Single**.
2. `Print Provider ID`: nhà in thực hiện, ví dụ **39 – SwiftPOD** hoặc **86 – Chill**.
3. `Variant ID`: lựa chọn cụ thể của provider, ví dụ **407765 – One size / Heart** trong SwiftPOD.

Chỉ lưu `catalog_item_id=2769` và `variant_id=407765` là **chưa đủ**. Django nay có thêm cột `print_provider_id`, để không nhầm SwiftPOD và Chill.

**Mapping mẫu chưa xác minh – không tạo thật nếu chưa kiểm định thiết kế:**

| Cột | Giá trị đã đối chiếu |
| --- | --- |
| `source_sku` | 16301 |
| `source_variant` | Heart Glass / Glass / 3x3 |
| `provider` | PRINTIFY (Workshop Django) |
| `catalog_item_id` | 2769 |
| `print_provider_id` | 39 |
| `variant_id` | 407765 |
| `print_area_key` | **Chưa xác minh mã vùng in chính xác** |
| `is_verified` | **FALSE** |

Thông số Printify API đã kiểm tra cho SwiftPOD / Heart:
- kích thước sản phẩm 76.2 × 76.2 × 6.35 mm, tương ứng 3 × 3 × 0.25 in;
- Economy US First $4.79 / Additional $0.49, `handlingTime` 4–8;
- Standard US First $5.89 / Additional $0.69, `handlingTime` 2–5;
- Priority/Express: không có US Variant Profile qua v2 Shipping API.
- 2 kết quả lặp trong mỗi phương thức có thể đến từ nhiều shipping plans, không tự hiểu là nhiều lựa chọn khách hàng hoặc nhiều đơn.

Giá là **Catalog rates**, không phải báo giá cuối cùng. `handlingTime` không phải thời gian vận chuyển đến địa chỉ cụ thể.

## Các trạng thái ma trận

- **Chưa cấu hình:** không có mapping cho SKU + biến thể + provider.
- **Chờ xác minh:** đã có mapping, `is_verified=False`.
- **Thiếu mã/vùng in:** mapping gắn cờ verified nhưng thiếu trường thiết yếu (đặc biệt `print_provider_id` với Printify).
- **Đã đánh dấu xác minh:** lưu cờ verified và đủ mã; **chỉ là hồ sơ cấu hình**, không chứng minh một đơn cụ thể có thể Send.

Tại Django Admin, từ giờ không được đánh dấu `is_verified=True` cho Printify nếu thiếu Print Provider ID dạng số hoặc Blueprint/Variant ID dạng số. Tất cả record cũ vẫn được giữ nguyên nhưng mapping thiếu Print Provider ID bị coi là chưa đầy đủ.

## Điều kiện trước khi gửi đơn Printify thật

1. Staff xác minh nhà in gốc tại Teeinblue/provider, chưa gửi hoặc đã hủy thành công; trạng thái `PAID/UNFULFILLED` của Shopify **không đủ làm bằng chứng**.
2. Vật liệu/kích thước/file ảnh cá nhân hóa đúng yêu cầu của SwiftPOD; URL Teeinblue xem được không chứng minh là file in hợp lệ.
3. Kích thước vùng in, artwork placement, quyền sử dụng thiết kế, API payload và shipping profile đạt yêu cầu.
4. Tách tài khoản/đơn Printify và đơn của Teeinblue; không vô tình tạo đơn song song.
5. Có cơ chế idempotency và đối soát trạng thái nhà in khi mạng lỗi, tracking/email phải nhận dữ liệu thật.

Tính năng mới **CHƯA tự động phát hiện sản phẩm tương đương**, **CHƯA tự gọi API gửi đơn** và **CHƯA gửi tracking/email**. Đây là bộ máy tái sử dụng mapping có kiểm soát, làm nền cho tự động hóa.

Đọc tiếp: `docs/PRINTIFY_V2_US_SHIPPING_METHODS.md`.
