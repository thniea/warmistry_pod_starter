"""Merchant Teeinblue read-only API probe.

Requires seller-scoped API key and a GET endpoint explicitly verified by
the user from their Teeinblue API Docs. Nothing is persisted; no PII printed.
"""
from django.core.management.base import BaseCommand, CommandError
from routing.teeinblue_readonly import TeeinblueReadError, fetch_order_structure


class Command(BaseCommand):
    help = "Đọc cấu trúc đơn Teeinblue (seller API), không hiển thị dữ liệu khách."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Mã đơn trên Teeinblue")

    def handle(self, *args, **opts):
        try:
            result = fetch_order_structure(opts["order"])
        except TeeinblueReadError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            self.style.SUCCESS(
                "Teeinblue trả về JSON hợp lệ (CHỈ ĐỌC). "
                f"Kiểu: {result['kind']}. "
                f"Số mục cấp đầu: {result.get('fields', result.get('records'))}."
            )
        )
        self.stdout.write(
            "Chưa tự xác nhận trạng thái gửi nhà in vì schema chưa đối chiếu. "
            "Không lưu DB, không in khách hàng và không gửi đơn."
        )
