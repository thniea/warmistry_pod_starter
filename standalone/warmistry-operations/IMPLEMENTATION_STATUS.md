# Warmistry Operations — handoff / bàn giao

**Ngày:** 21/11/2026  |  **Trạng thái:** Mã nguồn hoàn thành ở mức bản thử nghiệm kỹ thuật, CHƯA LIVE.

## Đã triển khai vào mã nguồn

1. Website độc lập: FastAPI, giao diện Jinja/CSS, đăng nhập Admin/Staff, session bảo vệ.
2. Lưu order/customer, thuộc tính khách tùy chỉnh và liên kết file in Shopify + Teeinblue.
3. SKU mapping hoặc nhân viên chọn Printify/Printway/Dreamship; không đoán xưởng từ tên hàng.
4. Duyệt từng file thiết kế, nhập SEND, xác nhận trước khi tạo order nhà cung cấp.
5. Một job cho từng đơn và từng xưởng; gửi một lần với mã tham chiếu; nhận trạng thái/shipments/tracking từ API, đối soát job kết quả không rõ.
6. Cron đồng bộ mỗi 5 phút (cấu hình Render), webhook Shopify và Dreamship; không tự gửi lệnh sản xuất ở tác vụ cron.
7. File Docker, Render Blueprint và GitHub Actions; CI tự kiểm thử khi push.

## Đã xác minh

- 15/15 bài kiểm thử mô phỏng thành công, bao gồm CSRF/HMAC, QA, tạo payload Printify/Dreamship, chặn gửi trùng, URL thiết kế nhiều mặt và đối soát mã đơn thật.
- Chưa thử bằng API credentials hay order của cửa hàng thật.
- Printway V3 cần xác nhận endpoints chính xác từ vendor.

## Bắt buộc người chủ tài khoản cấp quyền / xác nhận

- Đưa mã nguồn vào nhánh độc lập của repository GitHub riêng tư và duyệt merge theo quy trình của cửa hàng.
- Kết nối Render với GitHub và phê duyệt nếu nền tảng yêu cầu tạo dịch vụ trả phí; cập nhật secrets và HTTPS `PUBLIC_URL` trên hosting.
- Điền Shopify store domain, Client ID, Client Secret, webhook signing secret, quyền `read_orders`/`read_customers`.
- Cung cấp Teeinblue Seller API key / xác nhận định dạng dữ liệu order và trường xưởng gán theo Product Base.
- Cấp Printify token + Shop ID; Printway token + docs V3; Dreamship API key + signing secret.
- Kiểm tra Teeinblue còn tự đẩy đơn không; tắt đường gửi trùng trước khi cho phép bất kỳ lệnh sản xuất thật nào.
- Duyệt bản in mẫu, chi phí gửi thử và quyết định lúc nào tắt `PROVIDER_TEST_MODE`.

## Giả định/Quyết định

- Một store Shopify và một database riêng.
- Nhân viên có quyền QA/gửi đơn, chỉ Admin tạo nhân viên, sửa SKU mapping và đối soát lệnh uncertain.
- Tracking đồng bộ từ nhà cung cấp về dashboard, không tự ghi fulfillment Shopify.
- Printway đường dẫn API chưa biết thì chặn gửi; không thử nghiệm API viết lên order thật.
- Các file ảnh thiết kế là URL HTTPS, không tải xuống database hoặc GitHub.
- Không có thông tin khách hàng thật trong repository, test dùng fixture.

Mã nguồn: `app/` | test: `tests/` | cấu hình deploy: `render.yaml` | CI: `.github/workflows/ci.yml`.
