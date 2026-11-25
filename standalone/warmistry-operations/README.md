# Warmistry Operations

Hệ thống nội bộ quản lý dữ liệu Airtable (hoặc Shopify dự phòng) + file Teeinblue, duyệt trước khi gửi xưởng Printway hoặc Dreamship và đồng bộ trạng thái, tracking về dashboard.

[Quy trình làm việc theo ca và xử lý sự cố](docs/VAN_HANH.md)

## Chạy và triển khai

**Stack:** Python 3.12 + FastAPI / Jinja / CSS, SQLAlchemy, PostgreSQL production (SQLite local), Docker, Render web + cron, GitHub Actions. Không lưu dữ liệu khách hàng hoặc API secret lên GitHub. **Chưa có tài khoản thật được kết nối khi tạo dự án.**

### Local

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
python -m app.cli hash-password
# Điền giá trị hash được in ra vào ADMIN_PASSWORD_HASH trong môi trường.
# Export các biến trong .env bằng phương thức được shell hỗ trợ, hoặc dotenv.
export SESSION_SECRET=$(python -c 'import secrets;print(secrets.token_urlsafe(64))')
export ADMIN_EMAIL=owner@example.com
export ADMIN_PASSWORD_HASH='REPLACE_WITH_HASH_FROM_CLI'
uvicorn app.main:app --reload
```

Mở http://localhost:8000. Có thể để chưa có Shopify credentials: giao diện vẫn hoạt động với cơ sở dữ liệu rỗng. Tài khoản admin bootstrap ở lần chạy đầu tiên từ email/hash môi trường, không có mật khẩu mặc định.

### Production / GitHub

1. Đã có repository riêng tư Warmistry trên GitHub: bản FastAPI này có thể được đặt dưới thư mục `standalone/warmistry-operations/` trên một nhánh tính năng mà không ghi đè ứng dụng Django hiện tại. Render Blueprint nằm tại `standalone/warmistry-operations/render.yaml` và mỗi dịch vụ dùng `rootDir` tương ứng. Khi sử dụng repository riêng, điều chỉnh `rootDir` và đường dẫn Blueprint cho phù hợp.
2. Cung cấp các biến môi trường bí mật qua quản lý secrets của hosting; GitHub chỉ giữ code và workflow CI. Đặt `PUBLIC_URL` đúng HTTPS domain do Render cấp; cấu hình này phải cùng origin với frontend cho CSRF.
3. Blueprint tạo PostgreSQL, website, cron chạy 5 phút/lần và GitHub Actions kiểm thử mỗi push. Khi repo/nhánh được kết nối Render và được phê duyệt, auto-deploy bật trong blueprint. Không tự tạo dịch vụ trả phí.
4. Thực hiện migration có kế hoạch khi nâng cấp bản database trong tương lai (bản đầu tự tạo schema trống). Sao lưu PostgreSQL định kỳ và giới hạn quyền truy cập.
5. Giữ `PROVIDER_TEST_MODE=true` đến khi đơn mẫu qua QA và bạn xác nhận cho phép gửi sản xuất thật. Dreamship test orders không tính phí; Printify/Printway bị chặn gửi thật khi test mode.

## Luồng nghiệp vụ

**Teeinblue Product Base** → Shopify product/SKU → Shopify order → lấy customer, line item properties (`_tib_design_link_1` v.v.) → ánh xạ SKU/nhà cung cấp → kiểm tra file và biến thể → nhân viên đánh dấu **Duyệt file** → tích ô đã đối soát, bấm **Xác nhận gửi đơn** và xác nhận trong hộp thoại → API tạo order (một job/xưởng/đơn) → cron 5 phút hoặc webhook Dreamship → cập nhật tracking.

Teeinblue đã có Public API đọc order, nhưng tài liệu `partner-api-docs` xuất bản riêng **không phải** Seller API dùng để đọc dữ liệu của bạn. Vì chưa xác minh schema endpoint Seller Order Detail, phần mặc định lấy đường dẫn thiết kế từ Shopify properties và note attributes theo tài liệu Teeinblue. Có thể bật `TEEINBLUE_API_KEY` + `TEEINBLUE_ORDER_URL_TEMPLATE` sau khi có endpoint seller được nhà cung cấp xác minh. Nguồn xác minh: https://support.teeinblue.com/en/article/public-api-to-retrieve-teeinblue-data-1e3y72c/ và https://support.teeinblue.com/en/article/send-orders-to-fulfillment-providers-zqp1s0/.

**Quan trọng:** Hiện tại Teeinblue đang tự quản lý và gửi đơn cho xưởng. Trước khi dùng nút gửi trong Warmistry Operations cho đơn thật, phải tắt luồng gửi đơn trực tiếp từ Teeinblue và kiểm tra các app POD khác không tạo order trùng. Hệ thống này KHÔNG tự gửi khi sync Shopify.

### Product Base / SKU

Shopify không mặc nhiên cung cấp ID xưởng, blueprint, printarea của Teeinblue Product Base ở mọi line item. Hệ thống giữ `provider_hint` nếu tồn tại, nhưng **chỉ áp dụng mapping SKU hoặc phân công thủ công đã xác nhận**. Không tự suy đoán xưởng. Với SKU mới, vào **Xưởng & SKU** hoặc phần Mapping trong chi tiết đơn.

### Printify

Tạo đơn cá nhân hóa qua API với `print_provider_id`, `blueprint_id`, `variant_id`, `print_areas: {front:url}` và mã tham chiếu. Hỗ trợ artwork theo print area, không phải chỉ đặt lại Product ID cũ với hình in mẫu. Cần kiểm tra Order Approval trong Printify; có thể phát sinh phí sản xuất. API: https://developers.printify.com/

### Printway

Xây payload V3 gồm `item_sku`, `variant_id`, `made_in_location`, `product_location`, `unfulfill_quantity`, `artwork_front` và địa chỉ giao hàng. V3 base URL `https://apis.printway.io/v3`. Các đường dẫn create/detail cụ thể và format phản hồi cần xác nhận bằng tài khoản/cấp API thực tế, vì public docs cũ và SDK cộng đồng không xác nhận version endpoints cho tài khoản này. Bản code **cố ý chặn** gửi khi thiếu `PRINTWAY_CREATE_PATH` / `PRINTWAY_DETAIL_PATH` để tránh đặt đơn nhầm. Theo dõi tracking bằng polling sau khi đối soát. Nguồn: https://printway.io/en/blogs/notification-of-migration-to-the-new-printway-api-system, https://github.com/sellersmith/printway-sdk.

### Dreamship

Hỗ trợ POST `https://api.dreamship.com/v1/orders/`, `reference_id`, `test_order=true`, `item_variant` và danh sách `print_areas`. Webhook HMAC SHA256, polling trạng thái/tracking dự phòng. Nguồn: https://dreamship.com/solutions/api , https://docs.dreamship.com/reference/createorder.

### Bảo mật

- Đăng nhập riêng với Argon2id password hash; CSRF trên forms; signed, HTTP-only cookie, HTTPS-only trong production; đăng nhập bị giới hạn sau 5 lần sai trong 15 phút theo tài khoản+IP.
- Vai trò admin và staff; chỉ admin thêm nhân viên, cấu hình mapping và xem trạng thái tích hợp. Nhân viên có thể duyệt và gửi đơn theo quyền cấp. Các API secret và customer data chỉ lưu trong DB/private server environment, không gửi tới GitHub.
- Shopify order webhook kiểm tra HMAC và domain; Dreamship webhook kiểm tra HMAC; các webhook chưa xác thực của Printway không được chấp nhận công khai.
- Không tự retry nếu API create trả về kết quả không rõ, phải đối soát mã đã gửi với đơn tại xưởng để tránh trùng. Lần gửi mới dùng nguyên mã đơn Shopify (gồm cả dấu `#`) cho Dreamship `reference_id` và Printway `order_id`. Đơn đã gửi tra theo mã ghi nhận tại thời điểm gửi.
- File thiết kế không bị tải lên GitHub. Các đường dẫn file HTTPS chỉ lộ cho người đã đăng nhập. Nhân viên cần xác minh file có thể xem được trước khi duyệt.
- Shopify customer data là protected customer data; cần đủ quyền Shopify và đảm bảo chính sách bảo mật, lưu trữ và xóa dữ liệu khi vận hành thực tế.

### Những phần chưa sẵn sàng để khẳng định production

- Chưa có credentials Shopify, Teeinblue hay API xưởng; không có live order hay webhook thực tế được kiểm thử. Chỉ có kiểm thử fixture và HTTP mô phỏng.
- Printway V3 endpoint cụ thể cần đối chiếu với quyền API của tài khoản.
- Seller Teeinblue API Detail schema cần xác minh; đã có fallback Shopify Order API thông qua `_tib_design_link_*`.
- Đồng bộ tracking ở đây cập nhật **Warmistry Operations**, chưa tự ghi Shopify fulfillment; cần triển khai Shopify fulfillment mutation phù hợp fulfillment orders nếu muốn cập nhật cả Shopify.
- Thêm phân quyền nâng cao, chuẩn hóa webhook multi-shipment và cơ chế migration theo phiên bản khi lên production quy mô lớn.

## Kiểm thử

```bash
pytest -q
```

Luồng có fixture: đồng bộ đơn không tự gửi xưởng, lấy đúng thiết kế Teeinblue, duyệt file, chặn gửi thiếu mapping, gọi API giả lập, chặn gửi trùng, lưu snapshot, nhận trạng thái và tracking, bảo vệ webhook Shopify, CSRF đăng nhập và vai trò nhân viên.

## Tình trạng triển khai và giới hạn quyền truy cập (21/11/2026)

- **Đã tạo:** Website FastAPI và màn hình quản trị; schema dữ liệu; Shopify webhook HMAC + đọc GraphQL; chuẩn hóa Teeinblue Shopify properties; duyệt file; khóa gửi đơn theo job; kết nối Printify/Dreamship và adapter Printway V3 với endpoint xác minh; cron polling 5 phút; bảo vệ mật khẩu và vai trò; Docker, GitHub Actions và Render Blueprint.
- **Đã kiểm thử:** 15/15 bài thử tự động qua fixture và HTTP mô phỏng; `python -m compileall -q app` đạt. Chưa chứng nhận tích hợp tài khoản thật hoặc kiểm thử lệnh đặt hàng sản xuất thật.
- **Chưa được thực hiện:** Không có quyền truy cập GitHub repo, Render account hoặc các API key thật trong phiên soạn nguồn, nên chưa thể push lên GitHub, tạo website trên Internet hoặc chạy đồng bộ hàng thật. Repository chỉ được chuẩn bị để kết nối và tự deploy về sau.
- **Printway:** Tài khoản phải cung cấp đường dẫn create/detail V3 được xác nhận. Không tự thử create endpoint dự đoán.
- **Teeinblue:** Xưởng được chọn tại Product Base chưa được xác minh có trả về qua order API trong tài khoản thật, vì vậy quy tắc SKU/nhân viên phân công là nguồn quyết định; không tự gửi theo hint trong Shopify.
- **Gửi sản xuất:** Mặc định `PROVIDER_TEST_MODE=true`, Printify/Printway không gửi thật, Dreamship gửi test order khi xác nhận; cần phê duyệt và tắt các luồng Teeinblue gửi trùng trước khi cho phép sản xuất.
- **Trạng thái/tracking:** Đồng bộ xưởng về Warmistry Operations; chưa tự ghi fulfillment ngược lên Shopify.
- **Nhiều file in:** Teeinblue có thể trả nhiều URL `_tib_design_link_1`, `_2` mà không xác định mặt in. Đơn sẽ bị chặn gửi nếu cả hai đang trỏ vào cùng một print area. Nhân viên có thể nhập `front|https://...` và `back|https://...` trên từng dòng để map đúng vị trí.
- **Bảo mật:** Không nhập API token vào mã nguồn, issue tracker, email, chat công khai. Mỗi token chỉ đặt trong secret manager của hosting.

## Nguồn dữ liệu Airtable (22/11/2026)

**Airtable là nguồn đọc đơn chính**, không phải một nơi gửi đơn: bản ghi Airtable được đồng bộ vào PostgreSQL, còn duyệt file, mapping SKU, nhà cung cấp, trạng thái và tracking tiếp tục vận hành ở Warmistry Operations. **Không sửa dữ liệu Airtable và không gửi xưởng tự động.**

Trên **cả hai dịch vụ Render** (Web Service + Cron Job), cấu hình:
- ORDER_SOURCE=airtable
- AIRTABLE_BASE_ID=app... (Base ID của Warmistry 2026)
- AIRTABLE_TOKEN=pat... (chỉ lưu trong Render Environment, không bao giờ commit lên GitHub)
- AIRTABLE_SYNC_INTERVAL_MINUTES=15 (Cron vẫn chạy 5 phút/lần nhưng chỉ lấy Airtable sau mỗi 15 phút theo cấu hình)
- Tên bảng mặc định: [Sync] Orders, [Sync] Order items, [Sync] Product Management, [Sync] Customer. Nếu khác, sửa AIRTABLE_ORDERS_TABLE, AIRTABLE_ITEMS_TABLE, AIRTABLE_PRODUCTS_TABLE, AIRTABLE_CUSTOMERS_TABLE.
- AIRTABLE_FIELDS_JSON={} hoặc JSON mapping override khi tên cột khác, ví dụ {"orders":{"id":"Order ID","number":"Order Number"},"items":{"order_link":"Order","design":"Design Files"}}.

Tạo **Airtable Personal Access Token** tại https://airtable.com/create/tokens, chỉ cấp scopes data.records:read và schema.bases:read, chỉ cấp resource là base Warmistry 2026. Không dùng token của app Shopify cũ hoặc quyền write của Airtable.

Luồng kiểm tra: vào **Kết nối API → Kiểm tra Airtable → Xem báo cáo tên cột**. Chỉ sau khi xác nhận schema mới bấm Đồng bộ Airtable. Các tên cột và dữ liệu quan hệ trong tài khoản thật chưa được đối chiếu. API không tự đoán sai khóa Order–Order items; đơn không có item sẽ bị bỏ qua (có thống kê) và nếu toàn bộ item không nối được với order thì không nhập dữ liệu. Staff QA và mapping vẫn bắt buộc.

Airtable API có giới hạn số cuộc gọi; tần suất 15 phút là mặc định cho thử nghiệm, cần điều chỉnh theo số bản ghi và Airtable plan. API list records trả tối đa 100 records/trang; importer có giới hạn 100 trang/bảng/lượt và từ chối đồng bộ nửa chừng nếu vượt ngưỡng.

**Ảnh/file in:** Các trường Design/Artwork/Print file được chuẩn hóa thành link HTTPS. Airtable attachment URLs có thể hết hạn; không sử dụng attachment URL tạm làm tệp sản xuất lâu dài. Dùng link Teeinblue in cuối hoặc file storage có URL ổn định trước khi nhân viên duyệt. Xưởng được liệt kê trong Product Management chỉ là provider hint; cần mapping SKU đã xác nhận hoặc thao tác nhân viên, không tự gửi sản xuất.

Shopify webhook và Cron polling Shopify được bỏ qua khi ORDER_SOURCE=airtable. Các biến Shopify cũ được giữ lại để có thể khôi phục phương án dự phòng sau này mà không phải xóa secrets. PROVIDER_TEST_MODE=true được giữ nguyên trong lúc tích hợp.


### Teeinblue Seller API bổ sung dữ liệu cho đơn Airtable

Sau khi Airtable tải Orders, Order Items, Product Management và Customer vào PostgreSQL, Cron Job có thể đọc thêm chi tiết từ **Teeinblue Seller Public API**. Đây là luồng read-only, độc lập với API **Print Partner** dùng để xưởng nhận đơn.

Cấu hình **chỉ trên Cron Job** bằng Render Environment (không commit token hoặc URL chứa token):

- `TEEINBLUE_API_KEY`: API key tạo tại Teeinblue Portal → Extras → Integrations → Teeinblue API keys, scope đọc orders (`orders:read`) nếu có.
- `TEEINBLUE_ORDER_URL_TEMPLATE`: **URL GET Order Detail của Seller API đã được đối chiếu trong tài liệu của tài khoản Teeinblue**; thay giá trị order ID bằng `{order_id}`. Chỉ chấp nhận HTTPS host `api.teeinblue.com`. Không dùng đường dẫn tạo đơn hoặc tài liệu `partner-api-docs`.
- `SHOPIFY_SHOP_DOMAIN`: tên store .myshopify.com nếu cần kiểm tra domain khi Seller API trả tên store.

Cron chạy tối đa 10 order API GET mỗi lượt (5 phút), luân phiên qua các order đã lưu. Không phát sinh tạo đơn nhà in; không dùng URL không xác minh; nếu thiếu API key/endpoint thì log chỉ trả trạng thái `missing_api_key` hoặc `missing_verified_seller_endpoint`. Tránh truyền secrets qua chat.

**Quy tắc ghép:** Chỉ chấp nhận Teeinblue order khi response chứa Shopify order ID trùng chính xác với Airtable order đã nhập, và item khớp Shopify line item ID hoặc SKU/variant duy nhất. Bỏ qua các quan hệ không rõ thay vì gán sai. URL file thiết kế phải HTTPS, luôn hủy trạng thái QA cũ khi file thay đổi. Tên nhà in từ Teeinblue là `provider_hint` cho nhân viên kiểm tra, **không** tự bật nhà in hoặc tự gửi. Các mã fulfillment chỉ được lấp vào trường còn trống; snapshot của đơn đã gửi xưởng không thay đổi, có cờ cần đối soát khi tài liệu sản xuất đổi.

Seller API có thể yêu cầu endpoint hoặc định dạng JSON khác; mã nguồn chỉ hỗ trợ trường đã được nhận diện rõ ràng và sẽ không tự suy diễn nếu JSON không chứa Shopify order ID. Cần test với một đơn hàng thực tế bằng scope đọc trước khi tin dữ liệu để gửi sản xuất.
