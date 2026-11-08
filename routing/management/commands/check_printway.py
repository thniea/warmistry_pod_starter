"""Read-only Printway API v3 connection test.

Usage: python manage.py check_printway

The Printway v3 endpoint/header must be verified against merchant account docs
if the remote API changes. Does not rotate, generate, or revoke tokens.
"""
from django.core.management.base import BaseCommand, CommandError

from routing.provider_api import ProviderProbeError, check_printway


class Command(BaseCommand):
    help = "Kiểm tra kết nối Printway API v3 bằng token riêng (chỉ GET catalog)."

    def handle(self, *args, **options):
        try:
            result = check_printway()
        except ProviderProbeError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            "PRINTWAY API V3: ĐÃ NHẬN JSON THÀNH CÔNG TỪ PRODUCTS (READ-ONLY)"
        ))
        self.stdout.write("Endpoint: GET /v3/products/list?limit=1&page=1")
        if result["first_page_count"] is not None:
            self.stdout.write(
                "Số sản phẩm trong trang đầu: "
                + str(result["first_page_count"])
            )
        else:
            self.stdout.write(
                "Phản hồi JSON có cấu trúc khác dự kiến; cần đối chiếu "
                "Printway V3 API Docs trước khi lập mapping."
            )
        self.stdout.write(
            "Không thể suy ra mapping Glass/Ceramic chỉ từ kiểm tra kết nối."
        )
        self.stdout.write(
            "CHỈ GET: không tạo/hủy đơn, không đổi webhook, "
            "không làm mới/thu hồi token, không lưu database."
        )
