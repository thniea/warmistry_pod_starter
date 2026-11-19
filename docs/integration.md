# Tích hợp nhận đơn thử nghiệm

Endpoint POST `/routing/coursework/webhooks/orders-create/` bị tắt mặc định. Đặt `WARMISTRY_DEV_SHOP` và `WARMISTRY_DEV_WEBHOOK_SECRET` trong cấu hình bí mật của môi trường Dev Store. Dùng app riêng và HTTPS. Đăng ký `orders/create` theo quy trình Shopify được cấp quyền. Endpoint xác minh HMAC trên raw body, kiểm shop/topic/event ID, bỏ qua đơn thiếu cờ test và ghi receipt chống lặp trong cùng transaction. Order/Line GID có ràng buộc duy nhất. Request không được lưu nguyên văn và email khách không được ghi vào staging từ webhook.

Kết nối thật còn chờ Dev Store, app và HTTPS. Việc nhận Webhook hiện mới được kiểm thử bằng request ký cục bộ. Bước import tại màn hình coursework sử dụng fixture. Nếu cần thử đồng bộ thật, dùng kết nối Shopify chỉ đọc sẵn có với thông tin **Dev Store riêng** và chạy `check_shopify`, sau đó đối soát bằng `sync_shopify_order` trên database demo. Xác minh dữ liệu Teeinblue và cơ chế cấp quyền trước khi dùng quy trình thật.

[Tài liệu đăng ký webhook](https://shopify.dev/docs/apps/build/webhooks/subscribe) · [Tài liệu HMAC](https://shopify.dev/docs/apps/build/webhooks/verify-deliveries)
