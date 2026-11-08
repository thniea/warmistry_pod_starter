# Printify – kiểm tra Heart Glass Ornament (size guide + shipping Mỹ)

## Trạng thái đã quan sát trong dự án

- Shopify order **#WIT1175** mua **Heart Glass / Glass / 3x3** (Teeinblue SKU `16301`); đơn đang `PAID/UNFULFILLED`, nhân viên đã xác minh Dreamship là nhà in gốc, muốn chuyển sang Printway trước đó.
- Printway chưa tìm được biến thể thực sự khớp 3x3 Heart Glass. Đừng tạo mapping giả.
- Printify Catalog có **Blueprint 1611 – Crystal Glass Ornament**, Print Provider **332 – Printdoors**, **Variant 112437 – Heart / One Size**. Đây là **ứng viên để kiểm tra**, không phải đã được xác minh thay thế cho sản phẩm của Dreamship.
- Printify Blueprint 1362 từ Printed Mint chỉ trả biến thể Round theo pack size; không ưu tiên cho đơn Heart.

## Bước 1 – Cập nhật code

GitHub Desktop → Fetch origin → Pull origin (nhánh main). Không cần migrate hay đổi `.env`; tái sử dụng `PRINTIFY_API_TOKEN` trên máy.

## Bước 2 – Đọc thông số và shipping theo đúng variant

Trong Terminal PyCharm ở thư mục chứa `manage.py`:

```powershell
python manage.py inspect_printify_readiness --blueprint-id 1611 --provider-id 332 --variant-id 112437
```

Lệnh dùng API GET chính thức của Printify (read-only) để lấy:
- Blueprint và Print Provider để đối chiếu ID;
- Variant Heart `112437` (không chọn nhầm Round `112438`);
- Blueprint Size Guide (nếu Printify công bố);
- Shipping profiles: chỉ lấy **profiles có Variant ID 112437** và xem có **country=US**;
- Giá shipping first/additional nếu trả về, đổi **cents → USD**; handling time theo dữ liệu API.

Có thể kiểm tra biến thể Round làm đối chứng:

```powershell
python manage.py inspect_printify_readiness --blueprint-id 1611 --provider-id 332 --variant-id 112438
```

## Cập nhật Size Guide chính xác

Bản lệnh trước chỉ in tên cột `Heart, Round` và `Width, Height`, chưa in số đo. Code đã bổ sung đọc từng `types[].ranges[i]` tương ứng với `sizes[i]`, cùng đơn vị `units`.

Trang sản phẩm chính thức Printify của Blueprint 1611 hiện công bố **Heart rộng 3.10 in × cao 2.90 in**, **Round 3.00 × 3.00 in**. Dữ liệu này khác kích thước 3×3 được mô tả trên đơn Teeinblue. Vì vậy **không đánh dấu tương đương hoặc is_verified=True** nếu chưa có thông số vật lý gốc Dreamship và phê duyệt thay thế từ nhân viên.

Trang chính thức: https://printify.com/app/products/1611/generic-brand/crystal-glass-ornament

Trong PyCharm, chạy lại:

```powershell
python manage.py inspect_printify_readiness --blueprint-id 1611 --provider-id 332 --variant-id 112437
```

Nếu API không trả số đo trong `ranges`, lệnh hiện rõ không có số đo đọc được, không tự điền 3×3.

## Diễn giải

| Trường | Ý nghĩa |
| --- | --- |
| Size guide trống | Printify chưa cung cấp kích thước thực qua API này. `One Size` **không chứng minh 3x3 inch** |
| US shipping = YES | API Catalog có profile liệt kê US cho biến thể; chưa chứng minh đơn/địa chỉ cụ thể chắc chắn được giao |
| US shipping = NO | Chưa tìm thấy profile US cho biến thể qua endpoint này; chưa thể gửi |
| Handling time | Thông tin từ Catalog, không phải cam kết ngày giao |
| First item shipping | Giá vận chuyển tham khảo, không phải giá sản phẩm hay tổng tiền đơn |
| Stock None | Không đủ dữ liệu tồn kho; không diễn giải là còn hay hết hàng |

**Không gửi đơn thật**. Chỉ khi xác minh chất liệu Glass, hình Heart, kích thước thật 3x3 inch, độ phân giải và print areas, artwork Teeinblue đạt yêu cầu, năng lực giao Mỹ, và xưởng gốc đã hủy/dừng hoặc chưa gửi theo đối soát mới xem xét mapping verified.

## Bước 3 – Bằng chứng cần có trước khi ánh xạ

Gửi ảnh Terminal kết quả (không lộ token) và kiểm tra thông tin sản phẩm Heart Crystal Glass Ornament trên trang Printify/Printdoors về **kích thước vật lý và file thiết kế**. API Catalog v1 không tự xác nhận yêu cầu artwork cụ thể cho dòng hàng.

### Bảo mật và kỹ thuật

Lệnh chỉ gọi **GET**:
- `/v1/catalog/blueprints/{id}.json`
- `/v1/catalog/blueprints/{id}/print_providers.json`
- `/v1/catalog/blueprints/{id}/print_providers/{provider_id}/variants.json`
- `/v1/catalog/blueprints/{id}/size_guide.json`
- `/v1/catalog/blueprints/{id}/print_providers/{provider_id}/shipping.json`

Không gửi đơn, không ghi Shopify, không thay đổi Printify/Teeinblue, không sửa token, không lưu SQLite hoặc PII.

Nguồn API: https://developers.printify.com/ (Catalog API v1 – Blueprint, Size Guide, Variants, Shipping).
