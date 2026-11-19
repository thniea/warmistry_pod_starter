# Đối soát thiết kế Teeinblue

| Trường nghiệp vụ | Fixture đã thử | Đối soát trên Dev Store |
|---|---|---|
| Order và Line ID | Dùng namespace fixture:warmistry | Shopify Order GID và LineItem GID |
| SKU và biến thể | UAT-TEE/M, UAT-MUG/330 ml, UAT-TOTE/Standard | So sánh SKU Shopify, SKU Teeinblue và variant khách đã mua |
| Customization | Mã UAT-ART gắn một dòng | Kiểm order details và thuộc tính line thực tế |
| Print-file | Tham chiếu nội bộ, có PNG riêng theo mã và SKU | Đợi app tạo, đối chiếu print area và phiên bản theo dòng hàng |
| Preview | PNG demo hiển thị qua route có kiểm quyền | Xác minh dữ liệu mockup thực tế, tách với file sản xuất |

Tên `demo_customization_id` và `demo_design_url` dùng riêng trong fixture. Webhook chỉ nhập trường Shopify chuẩn ở thời điểm nhận. Repo đã có đồng bộ GraphQL và công cụ đối soát Teeinblue. Sử dụng chúng cho Dev Store sau khi xác minh cấu hình và quyền. Nếu thiếu URL, staging fixture hiện WAITING_DESIGN; gọi đồng bộ lại để thêm file trước import. Kết quả đủ URL vẫn cần Staff kiểm file trước khi duyệt xưởng.

[Teeinblue Order Details](https://support.teeinblue.com/en/article/order-details-1ldm1um/)
