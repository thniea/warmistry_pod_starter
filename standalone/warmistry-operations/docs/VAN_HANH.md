# Vận hành đơn hàng Warmistry

## Bắt đầu ca

1. Mở **Kết nối**, xem nguồn nhập đang dùng, lần đồng bộ Teeinblue và lần cập nhật trạng thái từ xưởng. Nếu giờ cập nhật ngừng tiến qua nhiều chu kỳ 5 phút, quản trị viên kiểm tra nhật ký web và cron trên Render.
2. Mở **Tổng quan → Cần đối soát**. Với mỗi đơn, kiểm tra trạng thái của từng sản phẩm trên Teeinblue, fulfillment của Shopify và mã đơn trên xưởng. Nếu đã có mã đơn xưởng, theo dõi đơn đó. Nếu các nguồn mâu thuẫn, ghi mã tham chiếu và kết quả kiểm tra vào ghi chú đơn.
3. Mở **Tổng quan → Cần duyệt file**. Con số lớn đếm dòng sản phẩm. Số đơn nằm ngay bên dưới. Một đơn có thể chứa nhiều sản phẩm và nhiều vùng in.

## Kiểm và duyệt đơn

1. Kiểm tra thanh toán, số lượng còn lại, địa chỉ giao và xưởng gốc từ Product Base Teeinblue.
2. Đối chiếu SKU, biến thể, chất liệu, kích thước, hình dạng và số mặt. Quản trị viên xác minh mã variant và Print Areas trong catalog Printway hoặc Dreamship. Giữ trạng thái cần đối soát khi thiếu bằng chứng. SKU có nguồn Printify cần xác minh phương án thay thế và đối soát xưởng gốc trước khi giao sản xuất.
3. Mở từng ảnh in trong chi tiết đơn. Kiểm tra tên, ảnh cá nhân hóa, mặt trước/sau, chiều ảnh và kích thước pixel. Khi cần sửa, chọn **Thay file** cho đúng vùng in, kiểm tra ảnh mới rồi duyệt lại. File gốc Teeinblue có thể dùng lại bằng chức năng khôi phục.
4. Đọc phần **Kiểm tra chi tiết** của từng xưởng. Khi mapping, file và địa chỉ hợp lệ, bấm **Duyệt file in**. Nếu thông tin trên đơn vừa thay đổi, tải lại trang và kiểm tra lại.

## Gửi và theo dõi

- Trong giai đoạn chuẩn bị, giữ Live Dispatch tắt. Với phép thử nội bộ, dùng đơn giả và API giả lập.
- Khi chủ shop cho phép gửi thật, chọn đơn và xưởng đã được phê duyệt cho lần gửi đầu. Kiểm tra chi phí, tài khoản xưởng và luồng tự gửi của Teeinblue. Mỗi đơn chỉ được chuyển qua một luồng gửi.
- Sau khi đối chiếu Teeinblue, Shopify và xưởng, nhân viên tích ô xác nhận đã đối soát, bấm **Xác nhận gửi đơn** và xác nhận xưởng trong hộp thoại. Lưu mã đơn xưởng trả về, theo dõi trạng thái và mã vận đơn trong chi tiết đơn. Kiểm tra từng kiện nếu giao một phần.
- Nếu hết thời gian chờ hoặc hệ thống báo **Cần đối soát**, tra mã tham chiếu Warmistry trên xưởng và lưu kết quả. Bấm gửi lần nữa có thể tạo đơn trùng. Nếu chưa xác định được đơn bên xưởng, giữ đơn để quản trị viên xử lý.
- Đầu ca tiếp theo, đối chiếu mã tracking mới với mã đơn xưởng và kiện hàng. Hàng chờ duyệt, hàng chờ đối soát và nhật ký hoạt động là ba nơi bàn giao giữa các ca.

## Tạm dừng gửi

Quản trị viên đặt `ENABLE_LIVE_DISPATCH=false` trên web service, chờ bản cấu hình có hiệu lực rồi kiểm tra mục **Kết nối**. Tiếp tục chạy cron để cập nhật các đơn đã gửi. Đơn đã được xưởng nhận cần được xử lý trực tiếp với xưởng nếu muốn hủy.
