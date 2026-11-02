# Quy ước nhóm

- Đây là skeleton cho Sprint 3, không phải toàn bộ thiết kế 15 bảng đã chốt trong Module 6.
- Shopify là hệ thống nguồn quản lý đơn/checkout; Django là hệ thống vận hành POD.
- Chỉ dùng dữ liệu khách hàng giả trong seed_demo.py.
- KHÔNG tạo đơn thực hoặc thay đổi trạng thái trên Shopify từ skeleton.
- Chỉ gửi đơn đến xưởng sau khi nhân viên đã phê duyệt phân bổ.
- Các sản phẩm của cùng một đơn gốc và cùng một xưởng được gộp vào một FulfillmentOrder.
- Không lưu Shopify API secrets hoặc Teeinblue keys trong git.
- Việc chuyển đơn hàng sang cơ sở dữ liệu thật cần ánh xạ đầy đủ các trường của Data Dictionary.
