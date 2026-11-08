"""Read-only Printify API connection test.

Usage:
  python manage.py check_printify
  python manage.py check_printify --shop-id 123456

Never creates or changes shops, products, orders, or webhooks.
"""
from django.core.management.base import BaseCommand, CommandError

from routing.provider_api import ProviderProbeError, check_printify


class Command(BaseCommand):
    help = "Kiểm tra kết nối Printify, đọc danh sách Shops và tùy chọn trang Products."

    def add_arguments(self, parser):
        parser.add_argument("--shop-id", default=None, help="Shop ID để đọc 1 trang sản phẩm.")

    def handle(self, *args, **options):
        try:
            result = check_printify(shop_id=options["shop_id"])
        except ProviderProbeError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS("PRINTIFY API: KẾT NỐI ĐỌC THÀNH CÔNG"))
        self.stdout.write(
            f"Shops: {result['shops_in_response']} trong phản hồi."
        )
        for shop in result["shops"]:
            self.stdout.write(
                f"  Shop ID: {shop['shop_id']} | {shop['title']}"
            )
        if result["product_count_page"] is not None:
            self.stdout.write(
                "Products (trang đầu, limit=1): "
                + str(result["product_count_page"])
            )
        self.stdout.write(
            "CHỈ GET: không gửi đơn, không thay đổi shop, webhook, "
            "không lưu database, không in API Key."
        )
