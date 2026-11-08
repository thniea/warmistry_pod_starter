# Warmistry POD – Kết nối Printify và Printway API (chỉ đọc)

## Mục tiêu

Xác minh Django có thể dùng thông tin xác thực riêng để đọc dữ liệu Printify và Printway trước khi xây dựng ánh xạ SKU/Variant và nút Change Provider & Send thật.

**Chức năng hiện tại chỉ có GET** tới nhà in; không gửi đơn, không hủy đơn, không thiết lập tracking hoặc webhook, không thay đổi shop. Không dùng đơn `#WIT1175` để thử tạo sản xuất.

## Bước 1 – Printify token

Tài liệu chính thức: https://developers.printify.com/ và https://help.printify.com/hc/en-us/articles/4483626447249-How-can-I-generate-an-API-token

- Đăng nhập Printify (tài khoản của Warmistry).
- **My Profile → Connections → Personal Access Tokens → Generate**.
- Đặt tên `Warmistry-Django-ReadOnly`.
- Chọn ít quyền nhất: `shops.read` và `products.read` (có thể bổ sung `catalog.read` khi kiểm tra catalog); `orders.read` chỉ khi muốn đọc đơn Printify ở giai đoạn tiếp theo.
- **Không chọn `orders.write`, `products.write` hay `webhooks.write`** trong lần đầu.
- Sao chép token một lần, lưu trong local `.env`. Token có thời hạn một năm theo Printify.

```dotenv
PRINTIFY_API_TOKEN=<token-do-ban-luu-tren-may>
```

Không đưa token lên GitHub hoặc ảnh chụp màn hình.

## Bước 2 – Printway token v3: ưu tiên giữ nguyên kết nối Teeinblue

- Printway công bố đã chuyển qua API **v3**, base `https://apis.printway.io/v3` (nguồn Printway: https://printway.io/en/blogs/notification-of-migration-to-the-new-printway-api-system).
- Mở https://printway.io/app/login → **Stores / Store → Connect APIs**.
- Tại đây có chức năng **Generate Token / Access Token**, và ở một số giao diện còn có **Refresh Token**.
- **Quan trọng:** Warmistry đang dùng Printway qua Teeinblue. *Không bấm Generate/Regenerate/Update/Destroy* cho token hiện tại cho đến khi Printway xác nhận thao tác đó không vô hiệu hóa token Teeinblue đang sử dụng. Nếu giao diện có token riêng khác, chọn token riêng cho Django; nếu chỉ có một token, liên hệ Printway Support hỏi có thể dùng thêm kết nối độc lập không.
- Khi đã có Access Token hợp lệ, chỉ lưu vào `.env`:

```dotenv
PRINTWAY_ACCESS_TOKEN=<printway-v3-access-token-rieng>
```

Django **không yêu cầu email/mật khẩu Printway**, không gọi API phát hành/thu hồi token.

Tài liệu vị trí: https://support.teeinblue.com/en/article/how-to-find-api-key-of-integrated-fulfillment-providers-12uddjq/

## Bước 3 – Chạy lệnh kết nối

GitHub Desktop → Fetch Origin → Pull Origin. Trong PyCharm ở thư mục có `manage.py`:

```powershell
python manage.py check
python manage.py test routing
python manage.py check_printify
python manage.py check_printway
```

Printify có thể hiển thị danh sách Shop ID. Có thể kiểm tra 1 trang sản phẩm bằng:

```powershell
python manage.py check_printify --shop-id 123456
```

Thay `123456` bằng **Shop ID thực được lệnh đầu tiên trả về**. Không đoán ID; không chọn shop mới nếu shop đã liên kết với Teeinblue.

Printway thử `GET https://apis.printway.io/v3/products/list?limit=1&page=1` với header `pw-access-token`. Endpoint/header được đối chiếu theo SDK cộng đồng Printway v3: https://github.com/sellersmith/printway-sdk và thông báo chuyển API v3 chính thức. Nếu API trả 404, 403 hoặc JSON không khớp, phải đối chiếu tài liệu API v3 **trong tài khoản Printway thực tế**; không tự coi kết nối thành công hoặc đổi sang API v1 cũ.

## Bước 4 – Kiểm tra catalog và mapping

Một kết nối API thành công **không chứng minh hai nhà in tương đương sản phẩm**.

Đơn `#WIT1175` sử dụng `fulfilled_sku=16301`, `Heart Glass / Glass / 3x3`, nhà in gốc Dreamship, nhân viên chọn Printway. Hệ thống phải tìm đúng mã sản phẩm **GLASS** Printway (nếu có), kích thước, vùng in, khả năng giao Mỹ; **không ánh xạ nó sang Ceramic**.

Trong Django `/routing/shopify/23/`, kiểm tra banner **Chưa có mapping phù hợp**. Chỉ bật `is_verified` sau khi có mã catalog/variant/print-area thật, kiểm tra file in.

## Bước 5 – Điều kiện trước khi gửi nhà in thật

- Khớp nhà in gốc, trạng thái Teeinblue và snapshot Shopify; nhân viên xác nhận đơn chưa gửi hoặc hủy xưởng cũ thành công.
- Bảo vệ khỏi gửi trùng trong lúc lỗi mạng (idempotency/đối soát remote).
- Ánh xạ đúng SKU/variant, print area, tệp in.
- Quyền API ghi đơn riêng, quản trị token và chế độ Manual approval nếu sử dụng Printify (Printify mặc định có chế độ tự duyệt đơn).
- Đối soát tracking thật rồi mới cập nhật Shopify/email.

**Phiên bản kết nối hiện tại chưa gửi bất kỳ POST tạo đơn nào.** Có thể kiểm tra API mà không ảnh hưởng đơn trên Shopify, Teeinblue, Dreamship, Printify, Printway.
