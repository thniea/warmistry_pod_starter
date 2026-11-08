# Printify Catalog – đối chiếu Blueprint, Provider và Variant (READ-ONLY)

## Đã xác nhận trên tài khoản Warmistry

`python manage.py check_printify` trả về **1 shop** có ID **28887343**, tên `My new store`. Điều này **chỉ chứng minh Printify API Token truy cập được tài khoản/shop**. Chưa chứng minh shop Printify đó đã kết nối với website Shopify Warmistry hoặc chứa sản phẩm. Không tạo liên kết tự động để tránh đụng đến Teeinblue.

Printway đã kết nối v3; Product Detail của `FSCO` và `RCO` cho thấy ứng viên **Ceramic**, khác với đơn thật `#WIT1175` (Heart **Glass** 3×3). Không ánh xạ Glass sang Ceramic.

## Cập nhật và chạy trong PyCharm

1. GitHub Desktop → Fetch origin → Pull origin.
2. Bản này **không có migration** và **không thay đổi .env**; tiếp tục sử dụng `PRINTIFY_API_TOKEN` đã cấu hình.
3. Kiểm tra các lệnh:

```powershell
python manage.py check
python manage.py check_printify --shop-id 28887343
python manage.py inspect_printify_catalog --keyword ceramic
python manage.py inspect_printify_catalog --keyword ornament
python manage.py inspect_printify_catalog --keyword glass
```

Nếu danh mục tìm thấy blueprint phù hợp, ghi nhớ **Blueprint ID** thực trả về. Ví dụ `123` dưới đây chỉ minh họa, phải thay bằng ID thật:

```powershell
python manage.py inspect_printify_blueprint --blueprint-id 123
```

Lệnh này sẽ in các **Print Provider ID** thực sự cung cấp Blueprint. Sau đó kiểm tra biến thể của provider (ví dụ `456` chỉ là ID minh họa):

```powershell
python manage.py inspect_printify_blueprint --blueprint-id 123 --provider-id 456
```

**Không tự dùng Printify Blueprint ID như là Product Code Printway hoặc SKU Teeinblue.** Đây là ba hệ thống mã khác nhau.

### Khi `check_printify --shop-id 28887343` trả 0 Products

Không có nghĩa Printify không sản xuất nhóm hàng đó. Printify phân biệt:
- **Shop Products**: sản phẩm đã tạo trong shop ID 28887343.
- **Catalog Blueprints**: danh mục chung có thể được sản xuất bởi nhiều Print Providers.

Đọc Catalogue theo các endpoint chính thức:
- `GET /v1/catalog/blueprints.json`
- `GET /v1/catalog/blueprints/{id}/print_providers.json`
- `GET /v1/catalog/blueprints/{id}/print_providers/{id}/variants.json`

Nguồn: https://developers.printify.com/

## Tiêu chí phê duyệt mapping kỹ thuật

Trước khi tạo hoặc đánh dấu `ProviderProductMapping.is_verified=True`, phải kiểm chứng:
- Chất liệu (Glass khác Ceramic/Acrylic), kiểu dáng và kích thước thành phẩm;
- Biến thể đúng (Printify Blueprint + Print Provider + Variant ID);
- Print areas, độ phân giải và khả năng dùng file in Teeinblue;
- In một mặt/hai mặt, chi phí, thời gian sản xuất và giao đến Mỹ;
- Đơn chưa gửi xưởng gốc hoặc đã hủy/dừng thành công, xác nhận bởi nhân viên.

### Ranh giới an toàn

Các lệnh Printify mới **chỉ GET Catalog**. Không tạo shop, sản phẩm hay đơn hàng; không làm thay đổi Shopify hoặc Teeinblue; không gửi email/tracking; không ghi database. **Không dùng đơn Shopify thật để thử gửi.**

**Bước sau khi Catalog phù hợp:** xây dựng bảng tương thích Printify/Printway/Dreamship theo nhiều SKU và cơ chế xem trước payload (không gửi), sau đó mới kiểm tra thử API ở môi trường test.
