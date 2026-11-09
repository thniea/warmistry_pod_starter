# Warmistry POD — Artwork & Routing Review

## Mục tiêu

Từ Operations Dashboard, chọn một đơn Shopify và nhấn
"Artwork & nhà in" để rà soát từng dòng hàng:
SKU Teeinblue, biến thể Shopify tại thời điểm đặt, tình trạng link
file thiết kế và mapping của Printify / Dreamship / Printway.

Trang: /routing/shopify/<id>/artwork-review/
Yêu cầu đăng nhập nhân viên Django, chỉ chấp nhận GET.
Không thay đổi dữ liệu nguồn, không gọi API hoặc tải file về máy.

## Ý nghĩa của kiểm tra Artwork

Tất cả kết quả chỉ là kiểm tra **metadata URL**:

- MISSING: không có link file thiết kế.
- PREVIEW_ONLY: chỉ có ảnh tùy biến xem trước.
- INVALID_REFERENCE: link không dùng HTTPS, có credential trong URL,
  trỏ tới localhost/private IP, sai cấu trúc hoặc có ký tự không an toàn.
- REFERENCE_ONLY: link HTTPS có cấu trúc cơ bản, chưa tải/đọc nội dung.

Ngay cả REFERENCE_ONLY vẫn **CHƯA KIỂM ĐỊNH** file thực:
định dạng, pixel, kích thước in, DPI, bleed, color profile, bố cục
và yêu cầu từng nhà in. Không được coi là file print-ready.
Không hiển thị URL gốc, token hoặc dữ liệu khách trong giao diện.

## So sánh nhà in

Dùng exact SKU + biến thể tại thời điểm đặt. Với mỗi nhà in, hiển thị
tình trạng mapping đã lưu và các trường còn thiếu. "Đủ trường nội bộ"
không chứng minh sản phẩm, chất liệu, kích thước 3x3 và vùng in phù hợp.
Nếu nhân viên đã ghi nhận nhà in gốc, nhà in đó không được xem là
ứng viên đổi sang chính nó.

Tất cả trạng thái giữ dispatch_allowed = false và
automatic_provider_selection = false. Không chấm điểm để tự chọn xưởng.
Nếu Shopify đã Fulfilled hoặc có tracking, hiển thị kết luận
không chuyển xưởng, bất kể mapping.

## Quy trình sử dụng

1. Mở http://127.0.0.1:8000/routing/
2. Chọn đơn Shopify Staging cần kiểm tra, bấm Artwork & nhà in.
3. Rà soát URL và mapping (chỉ xem, không gửi).
4. Nếu cần, xác minh file thật và trạng thái đơn trong hệ thống nhà in
   bằng thao tác có thẩm quyền, sau đó ghi lại bằng chứng riêng.
5. Không thử chuyển lại đơn đã Fulfilled.

Không có migration. Sau khi Pull origin, chạy script QA như trước:

    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify_and_start.ps1
