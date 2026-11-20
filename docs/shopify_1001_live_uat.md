# UAT tích hợp Shopify → Django · 20/11/2026

- Shopify Development Store: `warmistry-demo.myshopify.com`.
- App: WARMISTRY Django Demo, quyền `read_orders`, cài riêng trên Dev Store.
- Đơn thử [#1001](https://admin.shopify.com/store/warmistry-demo/orders/7322170785989), `PAID` qua Test Payment Gateway và `UNFULFILLED`.
- Cốc White / 11oz, SKU Shopify `war_1090520_9483638`, SKU Teeinblue `5257`. Đã đối chiếu mã cá nhân hóa, có ảnh xem trước và link thiết kế.
- Tổng Shopify 192.025 VND gồm 25 VND tiền hàng và 192.000 VND phí giao mô phỏng.
- Admin API GraphQL đồng bộ 2 lần, CSDL Django vẫn có 1 dòng staging của 1 đơn.
- Import bằng lệnh đọc API và xác nhận thủ công, với thông tin khách giả lập từ đơn thử. CSDL có 1 CustomerOrder, 1 OrderItem, 1 OrderItemDesign. Trạng thái `Imported_Review`, cả `confirmed` và `file_valid` đều False.
- Chưa có webhooks qua HTTPS, duyệt file thực tế, gửi xưởng hoặc tạo tracking/email cho #1001. Các bước vận hành đến đóng đơn đã có bằng chứng riêng bằng fixture.

## Tái lập

Cấu hình bí mật app trong `.env` của Django trên môi trường được cấp quyền. Sau đó:

```bash
python manage.py sync_shopify_order --order 1001 --test-only --save
python manage.py import_shopify_to_pod --order 1001
```

Lệnh thứ hai mặc định xem trước. Chỉ dùng `--save` khi cần tạo bản ghi và dữ liệu thử đã được đối chiếu. Bản ghi đã nhập không được tạo lặp.
