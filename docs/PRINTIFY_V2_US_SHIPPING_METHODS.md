# Printify v2 Shipping Methods – so sánh vận chuyển đến Mỹ

## Kết quả đã kiểm tra bằng API v1

Đối với Printify Glass Ornament, Single:
- Blueprint `2769`, SwiftPOD Provider `39`, Variant Heart `407765`.
- Printify Size Guide trả 76.2 × 76.2 × 6.35 (tương ứng 3 × 3 × 0.25 inch trên trang sản phẩm).
- API v1 trả hai shipping profiles cho `US`: First item 4.79 / Additional 0.49 USD và First item 5.89 / Additional 0.69 USD.
- API v1 không ghi rõ trên kết quả CLI hai mức này thuộc Economy hay Standard. **Không tự gán tên.**

Printify v2 có endpoint riêng cho Economy, Standard, Priority và Express, giúp tránh suy đoán. Nguồn chính thức: https://developers.printify.com/

## Bước 1 – Pull GitHub main

GitHub Desktop → Fetch Origin → Pull Origin; không migration, không token mới.

## Bước 2 – Đọc chi tiết từng phương thức

```powershell
python manage.py inspect_printify_shipping_methods --blueprint-id 2769 --provider-id 39 --variant-id 407765
```

Lệnh chỉ gọi tối đa **4 request GET** đến:
- `/v2/catalog/blueprints/2769/print_providers/39/shipping/economy.json`
- `/v2/catalog/blueprints/2769/print_providers/39/shipping/standard.json`
- `/v2/catalog/blueprints/2769/print_providers/39/shipping/priority.json`
- `/v2/catalog/blueprints/2769/print_providers/39/shipping/express.json`

Chỉ hiển thị record có `variantId=407765`, `country.code=US`, và `shippingType` đúng phương thức. Giá `amount` trong API được chia 100 để đổi từ cent sang USD.

Kết quả hiển thị `LISTED`, `NO_US_VARIANT_PROFILE`, hoặc `NOT_AVAILABLE` cho từng phương thức. Nếu API báo 401/403 hoặc dữ liệu không đúng schema, lệnh dừng và không suy đoán.

**Quan trọng:** `handlingTime` trong Shipping v2 là thời gian từ response API theo cấu trúc `from`/ `to`, không phải cam kết thời gian giao hàng cụ thể. Giá shipping chưa gồm giá sản xuất, thuế và các phụ phí phát sinh.

## Bước 3 – Liên hệ vào quy trình điều phối Warmistry

Các mục cần xác minh độc lập trước khi đánh dấu mapping đã được phê duyệt:
- SKU Teeinblue `16301` là Heart Glass / Glass / 3x3.
- Printify Blueprint `2769`, SwiftPOD `39`, Variant Heart `407765`.
- Chất liệu, kiểu hoàn thiện, vị trí Front và yêu cầu pixel/file in.
- Khả năng giao Mỹ và phương thức vận chuyển.
- Nhân viên xác minh Teeinblue/nhà in gốc Dreamship **chưa gửi**, hoặc việc hủy/dừng đã hoàn tất.
- Nếu nhân viên muốn chuyển `#WIT1175` sang Printify thay vì Printway, phải ghi nhận lựa chọn mới và xác minh lại trước khi xây dựng payload.

Lệnh **KHÔNG** tạo đơn, không thay đổi dữ liệu Shopify/Printify/Teeinblue, không thay đổi webhook, không ghi database và không in token.

Bước tiếp theo: xây dựng Product Mapping Engine + bản xem trước payload cho nhiều SKU, giữ nút gửi thật bị khóa đến khi kiểm định file in và chống gửi trùng hoàn tất.
