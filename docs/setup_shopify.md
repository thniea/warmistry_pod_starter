# Shopify Dev Store và Teeinblue

Trạng thái 19/11/2026: Dev Dashboard hiển thị màn hình đăng nhập. Cần tài khoản có quyền vào tổ chức Shopify và tạo Development Store riêng. Lần thiết lập này chỉ dùng WARMISTRY demo, SKU UAT-TEE, UAT-MUG, UAT-TOTE và khách giả lập.

1. Đăng nhập [Shopify Dev Dashboard](https://dev.shopify.com/dashboard). Hoàn thành xác thực trong trang Shopify nếu được yêu cầu.
2. Tạo Development Store riêng của nhóm. Chọn theme miễn phí và chế độ thanh toán thử nghiệm. Tắt các tùy chọn fulfillment tự động bên ngoài.
3. Tạo ba sản phẩm. Dùng đúng SKU và biến thể M, 330 ml, Standard tương ứng với mỗi loại trong Django demo nếu muốn đối soát dữ liệu.
4. Kiểm tra điều kiện phí của Teeinblue ngay tại màn hình cài. Tiếp tục khi xác nhận đủ điều kiện dùng miễn phí trên store thử nghiệm. Tạo một campaign áo cá nhân hóa, mở storefront để kiểm preview và order test.
5. Dùng Shopify test payment và dữ liệu giả. Lưu bằng chứng storefront, bản xem trước, đơn thử nghiệm và tham chiếu theo từng line. Che dữ liệu định danh và URL có chữ ký trước khi chia sẻ.
6. Nếu chuẩn bị được endpoint HTTPS riêng, cấu hình webhook theo [integration.md](integration.md).

Tài liệu chính thức: [Development stores](https://shopify.dev/docs/apps/build/stores/development-stores) · [Test orders](https://help.shopify.com/en/manual/checkout-settings/test-orders) · [Teeinblue Pricing FAQ](https://support.teeinblue.com/en/article/pricing-faqs-oyyie2/).
