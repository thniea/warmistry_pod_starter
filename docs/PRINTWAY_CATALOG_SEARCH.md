# Tra cứu Printway Catalog sau khi kết nối API thành công

Dành cho Warmistry POD (Django). Kết nối kiểm tra trước đó đã trả về JSON hợp lệ từ `GET https://apis.printway.io/v3/products/list`.

**Lệnh dưới đây CHỈ GET danh mục**, không gọi API tạo/hủy đơn, không lưu mapping hay đơn, không đọc thông tin khách hàng, không thay đổi webhook hay Access Token/Refresh Token.

## Bước 1: Pull code

Trong GitHub Desktop chọn `warmistry_pod_starter` → Fetch origin → Pull origin. Không cần migration; bản này chỉ bổ sung command và test.

## Bước 2: Tìm các sản phẩm glass / ornament

Trong Terminal PyCharm, tại thư mục có `manage.py`:

```powershell
python manage.py check
python manage.py inspect_printway_catalog --keyword glass --max-pages 5
python manage.py inspect_printway_catalog --keyword ornament --max-pages 5
```

Dùng `--max-matches 30` để in tối đa 30 kết quả và `--max-pages 10` nếu cần mở rộng nhưng KHÔNG rà soát quá nhiều request một lúc.

Kết quả in ra **Product Code**, tên sản phẩm, số biến thể và (nếu khớp từ khóa trong biến thể) **Variant ID, Item SKU, Variant Title**. Từ khóa cũng được lọc cục bộ để tránh kết quả API không liên quan.

**Lưu ý:** Printway có thể trả 10 sản phẩm dù query `limit=1`; vì vậy code không giả định limit được tuân thủ và có cơ chế dừng khi API trả cùng trang lặp lại. Tìm kiếm trong tối đa N trang **không phải toàn bộ Catalog**. Không tìm thấy không đồng nghĩa nhà in không có sản phẩm.

## Bước 3: Đối chiếu với đơn Shopify #WIT1175

Thông tin từ Teeinblue + Shopify:
- Source SKU: `16301`
- Variant title: `Heart Glass / Glass / 3x3`
- Nhà in gốc: Dreamship
- Nhà in đích: Printway

**Không dùng SKU 16301 làm Printway Item SKU.** Chỉ tra cứu sản phẩm GLASS tương ứng rồi xác minh Product Code và `variant_id` bên Printway. Nếu không có kính 3×3 đúng cấu hình hoặc shipping Mỹ, giữ mapping chưa xác minh.

## Bước 4: Chỉ sau khi xác minh thực tế

Mở Django Admin → Ánh xạ sản phẩm - nhà in:
- `source_sku=16301`
- `source_variant=Heart Glass / Glass / 3x3`
- `provider=PRINTWAY`
- `catalog_item_id=Product Code` Printway được xác minh
- `variant_id=Variant ID` Printway được xác minh
- `print_area_key=` vùng in phù hợp trong Product Detail Printway
- `is_verified=False` cho tới khi biết đủ material, kích cỡ, quy chuẩn file thiết kế, vùng in, và shipping.

**Không đưa dữ liệu demo vào mapping được xác minh.** Không sử dụng Ceramic Ornament hoặc nhầm sản phẩm Glass.

## Bước 5: Gửi kết quả cần thiết cho bước tiếp theo

Hãy gửi ảnh Terminal sau khi chạy `inspect_printway_catalog --keyword glass` hoặc `ornament`. Chỉ cần phần **Product Code / Variant ID / tên sản phẩm**, không có API Key hoặc thông tin khách hàng.

Tài liệu tham khảo về mẫu cấu trúc danh mục và biến thể v3: https://github.com/sellersmith/printway-sdk và https://printway.io/en/blogs/notification-of-migration-to-the-new-printway-api-system.

**Chưa có quyền gửi đơn thật:** Trạng thái Ready/UNFULFILLED không đủ chứng minh Teeinblue chưa gửi xưởng; tiếp tục yêu cầu xác nhận nhân viên và xử lý tránh gửi trùng khi xây dựng API.
