# Kiểm tra chi tiết sản phẩm Printway — Heart Glass Ornament

## Kết quả đã xác định từ tài khoản Warmistry

Sau khi kết nối Printway API thành công, lệnh Catalog Search (read-only) tìm được:

| Code | Product Name | Lý do xét |
| --- | --- | --- |
| CSSGO | Custom Shape Stained Glass Ornament | Có Glass Ornament trong tên |
| HGSC | Heart Stained Glass Suncatcher | Hình trái tim, nhưng sản phẩm Suncatcher |
| SGSO | Stained Glass Suncatcher Ornament | Tên có Glass và Ornament |
| GSWH | Custom Shape Glass Suncatcher for Window Hanging | Suncatcher, chưa khẳng định phù hợp |
| CPIAHO | Custom Photo Insert Acrylic Heart Ornament | Acrylic **không phải Glass** |

**Chưa khẳng định CSSGO/HGSC/SGSO là sản phẩm có thể thay thế cho Dreamship Heart Glass Ornament.**

## Bước 1 — Cập nhật code

Mở GitHub Desktop → Fetch origin → Pull origin.

Bản cập nhật chỉ bổ sung các lệnh và kiểm thử, **không có migration**.

## Bước 2 — Xem chi tiết 3 ứng viên

Tại PyCharm Terminal (thư mục có `manage.py`):

```powershell
python manage.py inspect_printway_product --code CSSGO
python manage.py inspect_printway_product --code HGSC
python manage.py inspect_printway_product --code SGSO
```

Nếu thấy 403/404, hoặc lỗi JSON, chụp **chỉ thông báo lỗi** và đối chiếu endpoint `POST /v3/products/detail` với tài liệu API trong tài khoản Printway; **không in token**.

### Vì sao sản phẩm detail dùng POST nhưng vẫn là chỉ đọc?

Trong API Printway v3, `POST /products/detail` với JSON `{"code":"CSSGO"}` là yêu cầu **lấy chi tiết sản phẩm** (theo SDK tham khảo). Mặc dù HTTP method là POST, endpoint này khác hoàn toàn với API **tạo đơn** `/orders/create`.

Chức năng mới chỉ kết nối đến URL cố định `https://apis.printway.io/v3/products/detail`; **không gửi đơn hàng, khách, địa chỉ, file thiết kế hoặc tracking**. Không ghi database và không gọi Refresh/Regen/Destroy Token.

## Bước 3 — Đọc các thông số

Lệnh in các trường nếu Printway trả về:

- Product Code và Product Name
- Variant Title, Variant ID và Item SKU
- Availability
- Attributes như kích thước, vật liệu
- Locations/made_in_location và product_location
- Print Area Key, Width/Height, Resolution, File Format

**Không tự suy kích thước thành phẩm từ Width/Height của Print Area:** chúng có thể là kích thước file/vùng in và đơn vị phải xác minh trong Printway.

**Không coi made_in_location=US đồng nghĩa đủ điều kiện giao Mỹ.** Shipping method thực tế cần kiểm tra riêng.

## Bước 4 — Đối chiếu đơn #WIT1175

Đơn Shopify `#WIT1175` có Teeinblue SKU `16301`, variant `Heart Glass / Glass / 3x3`, POD service gốc Dreamship, nhà in mới Printway (theo xác minh nhân viên trước đó).

Cần kiểm tra sản phẩm Printway có:
- Chất liệu thực sự tương thích: Glass (Stained Glass/Suncatcher có thể là sản phẩm khác, không tự coi là cùng sản phẩm).
- Hình dạng Heart và kích thước 3×3 đúng thông số vật lý.
- Tương thích thiết kế ảnh cá nhân hoá của khách, một/hai mặt và vùng in.
- Sản xuất và giao hàng đến Mỹ với thời gian và chi phí chấp nhận được.

Chỉ sau khi xác nhận đúng mới điền `ProviderProductMapping` cho `source_sku=16301`, `source_variant=Heart Glass / Glass / 3x3`, `provider=PRINTWAY`. Khi còn nghi ngờ, giữ `is_verified=False` và **không gửi sản xuất**.

## Giới hạn & hướng kế tiếp

- Danh mục ứng viên là kết quả từ Catalog Search, không có nghĩa có mapping đúng.
- Chưa tạo đơn test ở Printway, chưa bật quyền gửi thật; đơn `#WIT1175` là đơn thực và không được đưa vào gửi test.
- Sau khi biết Variant ID, Item SKU và Print Area thật, sẽ xây dựng **kiểm tra shipping Mỹ** và **payload preview** với dữ liệu giả, không tạo đơn thực.

Tài liệu tham khảo: [Printway API v3 migration](https://printway.io/en/blogs/notification-of-migration-to-the-new-printway-api-system), [SDK reference (community)](https://github.com/sellersmith/printway-sdk).

Không chia sẻ Access Token/Refresh Token hoặc nội dung đơn của khách qua ảnh chụp.
