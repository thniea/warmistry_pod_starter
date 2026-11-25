"""Read-time display of known system messages from earlier releases."""
import re


_ACTIVITY_DETAILS = {
    ('fulfillment_sync', 'Đã đồng bộ trạng thái và tracking hiện có từ Teeinblue.'):
        'Synced the current status and tracking from Teeinblue.',
    ('payment_observed', 'Nguồn đơn ghi nhận trạng thái đã thanh toán.'):
        'The order source marked the order as paid.',
}
_STORED_ERRORS = {
    'Cần kích thước và DPI đã xác minh cho mặt in.':
        'Verified dimensions and DPI are required for this print area.',
    'Kích thước hoặc DPI ngoài phạm vi xử lý.':
        'The dimensions or DPI are outside the supported range.',
    'Ảnh phải nhỏ hơn hoặc bằng 12 MB.':
        'The image must be 12 MB or smaller.',
    'Dùng ảnh tĩnh PNG, JPG hoặc WebP tối đa 16 megapixel.':
        'Use a still PNG, JPG or WebP image of up to 16 megapixels.',
    'Không đọc được ảnh nguồn.':
        'The source image could not be read.',
    'Ảnh PNG vượt quá 12 MB.':
        'The PNG exceeds 12 MB.',
    'Khuôn phải đúng kích thước và có cả phần in đục và phần trong suốt.':
        'The mask must match the print dimensions and contain both opaque and transparent areas.',
    'Nguồn ảnh chưa được xác minh. Hãy tải ảnh gốc lên.':
        'The image source is unverified. Upload the original image.',
    'Ảnh từ nguồn vượt quá 12 MB.':
        'The source image exceeds 12 MB.',
    'Chưa lấy được ảnh từ nguồn. Kiểm tra file gốc trên Teeinblue.':
        'Could not fetch the source image. Check the original file in Teeinblue.',
    'OpenAI chưa trả về ảnh dùng được. Kiểm tra quyền API, hạn mức và lịch sử trước khi tạo lại.':
        'OpenAI did not return a usable image. Check API access, quota and request history before trying again.',
    'Bản AI không có nội dung bên trong vùng in.':
        'The AI draft contains no artwork inside the print area.',
    'Nguồn khuôn ảnh không hợp lệ.':
        'The photo mask source is invalid.',
    'Kích thước file Teeinblue khác canvas đã đăng ký. Hãy đối chiếu mặt in.':
        'The Teeinblue file dimensions differ from the registered canvas. Check the print area.',
    'Tỷ lệ lớp ảnh nằm ngoài phạm vi đã xác minh.':
        'The photo layer scale is outside the verified range.',
    'File khuôn chưa có đường cắt trong suốt để đối chiếu.':
        'The mask has no transparent cutout to check against the design.',
    'Lớp ảnh nằm ngoài mặt in.':
        'The photo layer falls outside the print area.',
    'Khuôn ảnh chưa có vùng sử dụng được.':
        'The photo mask contains no usable area.',
    'Ảnh ChatGPT khác tỷ lệ mẫu. Hãy xuất lại và giữ nguyên khung ảnh đính kèm.':
        'The ChatGPT image has a different aspect ratio from the template. Export it again using the attached frame.',
    'Phần ảnh mới còn hở. Hãy xuất lại theo mẫu của mặt in.':
        'The new image leaves a gap. Export it again using the print area template.',
    'Ảnh vẫn chứa vùng đánh dấu hồng. Hãy tải kết quả đã mở rộng nền.':
        'The image still contains the pink guide. Upload the result with the background extended.',
    'Tạo ảnh bị gián đoạn. Kiểm tra lịch sử API trước khi thử lại.':
        'Image generation was interrupted. Check the API request history before retrying.',
    'Lệnh gửi gián đoạn. Đối soát mã Warmistry với xưởng.':
        'Dispatch was interrupted. Reconcile the Warmistry reference with the provider.',
    'Xưởng chưa trả về mã đơn hợp lệ.':
        'The provider did not return a valid order ID.',
}


def activity_detail(detail, event):
    # Notes, customer personalization, provider messages and IDs pass through verbatim.
    if event in ('photo_window_registered', 'ai_artwork_selected') and detail:
        if re.match(r'^Dòng [0-9]+ · ', detail):
            return 'Line item ' + detail.removeprefix('Dòng ')
    return _ACTIVITY_DETAILS.get((event, detail), detail)


def system_error(message):
    return _STORED_ERRORS.get(message, message)


def customer_display_name(name):
    return 'Customer' if name == 'Khách hàng' else name


def personalization_label(key):
    return {'Tên': 'Name', 'Năm': 'Year'}.get(key, key)
