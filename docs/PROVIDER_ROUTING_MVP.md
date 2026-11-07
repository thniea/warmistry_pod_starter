# Warmistry POD — Provider Routing MVP (chế độ mô phỏng)

## Mục tiêu và giới hạn

Đây là **bản demo có chức năng** cho việc đổi nhà in theo dòng hàng và gom các dòng cùng nhà in thành một Fulfillment Order. Chỉ đơn **DEMO-ROUTE-*** không có Shopify ID mới được phép mô phỏng gửi đơn.

**Bản này KHÔNG làm các việc sau:**
- KHÔNG gửi đơn thật tới Printify, Dreamship hoặc Printway;
- KHÔNG hủy đơn Teeinblue đã gửi, không sửa Product Base;
- KHÔNG tạo tracking thật, KHÔNG sửa Shopify;
- KHÔNG gửi email cho khách (chỉ tạo EmailLog với result=Simulated);
- KHÔNG tự suy ra xưởng mặc định của Teeinblue nếu chưa xác minh Product Base;
- KHÔNG tự nhập mọi đơn Shopify vào CustomerOrder chính thức.

Các trường `DEMO-...` không phải mã catalog/variant API hợp lệ của nhà in.

## Quy trình kiểm thử **một lần**

**1.** Trên GitHub Desktop, Fetch origin → Pull origin sau khi phiên bản được merge vào main.

**2.** Tại Terminal PyCharm đứng trong thư mục có `manage.py`:

```powershell
Copy-Item .\db.sqlite3 .\db_backup_before_routing.sqlite3
python manage.py migrate
python manage.py check
python manage.py test routing
python manage.py demo_full_flow --run
python manage.py runserver
```

**3.** Mở http://127.0.0.1:8000/routing/ và đăng nhập bằng tài khoản Django Admin.

**4.** Chọn **DEMO-ROUTE-001** rồi xem:
- Dòng Ornament Round, Heart, nhà in gốc Printify và nhà in được chọn Dreamship;
- 01 Fulfillment Order `SIM-FUL-...` gồm 02 dòng (cùng xưởng được gộp);
- Tracking `SIM-TRACK-...` chỉ là mã giả;
- EmailLog result `Simulated`, chưa gửi ra ngoài;
- Nhật ký điều phối và lịch sử lựa chọn nhà in.

Lệnh `demo_full_flow --run` đã mô phỏng gửi; không bấm lại để gửi lần hai.
Nếu muốn tự bấm **Confirm & Send – MÔ PHỎNG** trong giao diện, dùng **một database test mới**, chạy `python manage.py demo_full_flow` không có `--run` rồi thực hiện trên giao diện.
**Không xóa hoặc khôi phục database thật để reset demo.**

## Đồng bộ nhiều đơn Shopify (chỉ vào staging)

```powershell
python manage.py sync_shopify_recent --limit 20
python manage.py sync_shopify_recent --limit 20 --save
```

Cần cấu hình Shopify read_orders trong `.env`. `--save` chỉ tạo/cập nhật ShopifyOrderStaging và ShopifyLineStaging, không đọc tên/email/địa chỉ, không sinh đơn sản xuất. Tất cả dữ liệu Shopify thật chỉ được hiển thị ở bảng *Shopify Staging* trong dashboard, chưa thể thực hiện thao tác gửi nhà in.

## Cơ chế mapping và an toàn

- `ProviderProductMapping`: mã SKU gốc/biến thể → nhà in, catalog item ID, provider variant ID, print area.
- `is_default`: dùng để xác nhận nhà in ban đầu của Product Base sau khi đối chiếu nguồn Teeinblue, **không thể tự suy đoán từ Collections**.
- `is_verified`: chỉ bật khi nhóm đã kiểm tra tương thích giữa sản phẩm, vùng in và file thực tế.
- Trước gửi mô phỏng, hệ thống kiểm tra: mapping hoạt động/đã xác minh, năng lực xưởng, file thiết kế được xác nhận, một nhà in mặc định rõ ràng, không tồn tại Fulfillment trước đó.
- `AllocationDecision` được ghi khi nhân viên xác nhận; mọi dòng cùng nhà in trong đơn được gộp 1 Fulfillment, có nhật ký và chống gửi trùng.
- **Đơn Shopify thật**, đặc biệt đơn đã Fulfilled, không được gọi chức năng mô phỏng gửi từ giao diện hoặc service.
- Nếu nhà in gốc đã nhận đơn thật, cần xác nhận dừng/hủy trước khi có thể chuyển nhà in mới.

## Các tích hợp cần phát triển để vận hành thật

1. Đọc và xác minh thông tin xưởng đã gán ở **Teeinblue Product Base** và trạng thái đã gửi nhà in, thay vì mặc định phân bổ mới.
2. Provider adapters: Printify, Dreamship, Printway với API có quyền tạo/hủy/tra cứu và idempotency.
3. Mapping item/variant/print area thật (không dùng SKU demo), kiểm tra file in chất lượng.
4. Webhook hoặc polling để nhận carrier/tracking thật, đối chiếu trạng thái nguồn và xử lý nhiều kiện hàng.
5. Shopify Fulfillment API có quyền ghi phù hợp và kiểm soát thông báo trùng.
6. Bảo mật: không lưu API key vào GitHub; triển khai HTTPS, phân quyền nhà in và bảo vệ thông tin khách.
7. Phân biệt **trạng thái đơn của Shopify** với trạng thái xử lý riêng của Django; không tự sản xuất lại đơn lịch sử.
8. Loại bỏ giới hạn `ShipmentTracking` 1:1 với Fulfillment nếu provider có thể chia nhiều kiện.

## Kiểm thử tự động

GitHub Actions chạy:
- `python manage.py check`
- `python manage.py makemigrations --check --dry-run`
- `python manage.py test routing --verbosity 2`

Mọi bài kiểm thử dùng SQLite tạm, dữ liệu giả `example.test` và không dùng credential.
