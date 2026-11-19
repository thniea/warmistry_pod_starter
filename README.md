## Core Artwork & Routing Preflight (one-command update)

The latest safe MVP adds PNG/JPEG/PDF staff upload analysis and a
fail-closed three-printer routing decision screen. From the staff
Operations Dashboard, open a Shopify order's "Artwork & nhà in" screen,
then select the Technical Check link for a line. Target dimensions and
DPI entered by the operator are UNVERIFIED reference thresholds, not
confirmed provider print specifications. No real Send, Cancel, Shopify
update or artwork URL download is enabled.

On Windows, after pulling main, run the existing single command:

    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify_and_start.ps1

It installs requirements (Pillow/pypdf as needed), checks Django and schema
drift, runs every routing regression test, generates local operational
reports, and starts the server. Details: docs/CORE_ARTWORK_ROUTING_BATCH.md

> **Kiểm tra toàn bộ routing chỉ bằng một lệnh (Windows):** sau khi Pull main, chạy `powershell -ExecutionPolicy Bypass -File .\scripts\verify_and_start.ps1`. Script tự chạy Django check → kiểm tra migrations → bộ test routing → xuất báo cáo CSV an toàn → khởi động máy chủ. Trang tổng hợp: `/routing/audit/`. [Chi tiết](docs/BATCH_ROUTING_AUDIT.md). Không gửi đơn thật.

> **Mapping Matrix dùng chung:** [Ma trận SKU Teeinblue + biến thể cho Printify/Dreamship/Printway](docs/REUSABLE_PRODUCT_MAPPING_MATRIX.md). Trang mới: `/routing/mapping-matrix/`. Với Printify lưu riêng Print Provider ID, không tạo đơn thật.\n\n> **Printify Shipping V2 (chỉ GET):** [Kiểm tra Economy/Standard/Priority/Express cho đúng Variant và US](docs/PRINTIFY_V2_US_SHIPPING_METHODS.md) bằng `python manage.py inspect_printify_shipping_methods --blueprint-id 2769 --provider-id 39 --variant-id 407765`. Không tạo đơn.\n\n> **Printify Heart variant & US Shipping (read-only):** [Kiểm tra Variant 112437 – Heart, Blueprint 1611](docs/PRINTIFY_VARIANT_US_SHIPPING_REVIEW.md) bằng `python manage.py inspect_printify_readiness --blueprint-id 1611 --provider-id 332 --variant-id 112437`. Đọc Size Guide/Shipping, không tạo đơn.

> **Printify Catalog (read-only):** [Hướng dẫn tìm Blueprint, Print Provider và Variant](docs/PRINTIFY_CATALOG_BLUEPRINT_REVIEW.md). Dùng `inspect_printify_catalog` và `inspect_printify_blueprint`; không tạo đơn, không thay đổi Shopify hoặc Teeinblue.

> **Printway Product Detail:** [Xem mã biến thể, SKU và vùng in của sản phẩm ứng viên](docs/PRINTWAY_PRODUCT_DETAIL_REVIEW.md) bằng `python manage.py inspect_printway_product --code CSSGO`. Chỉ tra cứu danh mục, không tạo đơn.

> **Printway Catalog:** [Tra cứu theo từ khóa và mã biến thể](docs/PRINTWAY_CATALOG_SEARCH.md) bằng `python manage.py inspect_printway_catalog --keyword glass`. Chỉ đọc, không gửi đơn thật.

> **Kết nối Printify & Printway (chỉ đọc):** Có [hướng dẫn lấy token và lệnh kiểm tra kết nối](docs/PRINTIFY_PRINTWAY_API_CONNECTION.md). Không tạo đơn thật, không thay đổi webhook hoặc token của Teeinblue.\n\n> **Bước tiếp theo – Shopify Review Queue:** [Hướng dẫn kiểm tra đơn PAID/UNFULFILLED](docs/SHOPIFY_REVIEW_QUEUE.md), lệnh `refresh_shopify_review_queue` và giao diện hàng chờ riêng tại `/routing/`. Chỉ dùng để sàng lọc và ghi xác minh; **chưa gửi đơn thật**.

> **Shopify-first (Phase 2B):** Shopify là nguồn Order/Fulfillment, có [giao diện đối chiếu trạng thái và nhật ký xác minh nhà in gốc](docs/SHOPIFY_FULFILLMENT_STAFF_REVIEW.md). Teeinblue API không còn là điều kiện bắt buộc để vận hành bước đối chiếu. **Chưa bật tạo đơn thật hay tracking/email thật.**

> **Phase 2 (kiểm tra an toàn trước khi gửi đơn thật):** Đã bổ sung [báo cáo preflight Teeinblue/Shopify/Dreamship](docs/PHASE2_LIVE_PROVIDER_SAFETY.md), lệnh kiểm tra Shopify Staging và chức năng xem điều kiện chặn theo nhà in trong `/routing/`. Đây là bản **CHỈ ĐỌC**, tuyệt đối chưa gửi đơn/email/tracking thật.

> **Cập nhật 07/11/2026:** Repository đã có [Provider Routing MVP](docs/PROVIDER_ROUTING_MVP.md): giao diện điều phối tại `/routing/`, ánh xạ SKU/biến thể–nhà in, gửi Fulfillment/tracking/email **mô phỏng**, một lệnh demo và kiểm thử tự động. Có kết nối đọc Shopify/Dreamship để xác minh API. **Chưa gửi đơn, tracking hay email thật** qua các nhà in.

# Warmistry POD Manager — Sprint 3 starter

Bộ mã nguồn khởi tạo **Django 5.2 LTS** để nhóm thử database, admin và dữ liệu demo trên máy Windows. KHÔNG phải phần mềm quản lý sản xuất đã hoàn thiện và KHÔNG kết nối vào cửa hàng Shopify thật.

## Yêu cầu
- Windows 10/11, Python 3.12 hoặc 3.13, PyCharm hoặc VS Code.
- Internet lần đầu để `pip install` dependencies.

## Cài đặt trong PyCharm Terminal (PowerShell)
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python manage.py makemigrations pod
python manage.py migrate
python manage.py createsuperuser
python manage.py seed_demo
python manage.py runserver
```
Nếu máy chỉ có Python 3.13, đổi dòng đầu thành `py -3.13 -m venv .venv`.
Nếu PowerShell không cho kích hoạt, có thể dùng `cmd` với `.venv\Scripts\activate.bat` hoặc chạy trực tiếp `.\.venv\Scripts\python.exe` thay cho `python`.

## Kiểm tra
- http://127.0.0.1:8000/ — trả về JSON trạng thái skeleton.
- http://127.0.0.1:8000/admin/ — đăng nhập để kiểm tra các bảng dữ liệu.
- Tìm đơn DEMO-ORD-001 gồm 3 dòng, 2 xưởng, 2 FulfillmentOrder, 2 tracking giả.

## Mức độ hoàn thành
- Có schema từ các Django model cơ bản, Django Admin, migration khi nhóm chạy lệnh, seed giả.
- Chưa tự nhập dữ liệu Shopify, chưa xác thực webhooks, chưa tạo/sử dụng API Teeinblue, chưa tích hợp email/tracking với dịch vụ thực.
- Để bảo vệ Sprint 3: chụp bằng chứng chạy `makemigrations`, `migrate`, Django Admin, dữ liệu mẫu và GitHub repository.

## Kiểm tra kết nối Shopify (chỉ thực hiện sau khi có quyền ứng dụng)
1. Shopify Admin/Dev Dashboard: tạo và cài app với scope `read_orders` cho đúng cửa hàng.
2. Cấu hình `SHOPIFY_SHOP` bằng tên miền `...myshopify.com` (KHÔNG phải warmistry.com), và Client ID/Secret trong `.env`.
3. Kiểm tra app và store cùng tổ chức nếu dùng client credentials grant.
4. Chạy `python manage.py check_shopify`: chỉ đọc tối đa 3 đơn, in tên đơn, trạng thái và tên các thuộc tính tùy biến. Không ghi dữ liệu và không in URL thiết kế.
5. Nếu báo lỗi `shop_not_permitted`: Shopify cần quy trình OAuth khác; không cố chuyển Client ID/Secret thành token.

## Khi đưa lên Internet
- Không sử dụng DEBUG=1. Tạo secret key mạnh trong biến môi trường.
- Cấu hình ALLOWED_HOSTS, HTTPS, phân quyền, sao lưu và database phù hợp.
- Không đưa file `.env`, `db.sqlite3` hoặc thông tin khách hàng thật lên GitHub.

## Demo học phần Shopify Dev Store → POD Manager → 5 xưởng

Bản demo coursework giữ riêng dữ liệu và màn hình. Có thể chạy trọn luồng từ
staging fixture, duyệt file, chia fulfillment, cập nhật tracking, EmailLog và
đóng đơn. Chạy các lệnh sau trong PowerShell ở thư mục repo (sau khi đã cài Python):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:WARMISTRY_DB_PATH = "coursework-demo.sqlite3"
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py createsuperuser
.\.venv\Scripts\python.exe manage.py seed_coursework --accounts
.\.venv\Scripts\python.exe manage.py test routing.test_coursework
.\.venv\Scripts\python.exe manage.py runserver
```

Mở `http://127.0.0.1:8000/routing/coursework/`. Staff dùng tài khoản vừa tạo bằng
`createsuperuser`. Tài khoản xưởng `warmistry-uat-a` đến `warmistry-uat-e`
dùng mật khẩu riêng nhập trong terminal. Tùy chọn `--ready` nạp ngay bản fixture
đủ thiết kế. Giữ SMTP tắt cho demo offline. Trước migrate trên database đã có,
dừng server và sao lưu database. Quy trình checkout, webhook live và email nhận
thực tế phụ thuộc quyền bên ngoài.

[Tài liệu xưởng](docs/workshop_workflow.md) · [Kịch bản video](docs/coursework_demo.md) ·
[Kết quả kiểm thử](docs/uat_results.md) · [Trạng thái triển khai](docs/known_issues.md)
