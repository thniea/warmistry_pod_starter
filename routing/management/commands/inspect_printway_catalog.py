"""Read-only search of Printway product catalog by name/variant.

Examples:
  python manage.py inspect_printway_catalog --keyword glass
  python manage.py inspect_printway_catalog --keyword ornament --max-pages 5

Do not use these results to set is_verified=True automatically.
"""
from django.core.management.base import BaseCommand, CommandError

from routing.printway_catalog import search_printway_catalog
from routing.provider_api import ProviderProbeError


class Command(BaseCommand):
    help = "Tìm mã Catalog/Variant Printway theo từ khóa (CHỈ GET)."

    def add_arguments(self, parser):
        parser.add_argument("--keyword", required=True, help="glass, ornament, ...")
        parser.add_argument("--max-pages", type=int, default=3, help="1–10 trang")
        parser.add_argument("--max-matches", type=int, default=20, help="1–40 kết quả")

    def handle(self, *args, **opts):
        try:
            result = search_printway_catalog(
                opts["keyword"],
                max_pages=opts["max_pages"],
                max_matches=opts["max_matches"],
            )
        except ProviderProbeError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            "PRINTWAY CATALOG – ĐÃ ĐỌC THÀNH CÔNG (CHỈ GET)"
        ))
        self.stdout.write(
            f"Từ khóa: {result['keyword']} | Đã xem: {result['pages']} trang, "
            f"{result['examined']} mã sản phẩm (không phải toàn bộ catalog)."
        )
        for record in result["matches"]:
            self.stdout.write(
                f"Product code: {record['code']} | {record['name']} "
                f"| Biến thể trong phản hồi: {record['variant_count_in_response']}"
            )
            for v in record["matched_variants"]:
                self.stdout.write(
                    f"  Variant ID: {v['variant_id']} "
                    f"| SKU: {v['item_sku']} | {v['variant_title']}"
                )
        if not result["matches"]:
            self.stdout.write(
                "Chưa tìm thấy trong phạm vi trang đã kiểm tra; không có nghĩa "
                "Printway không bán sản phẩm này."
            )
        if result["truncated"]:
            self.stdout.write(
                "LƯU Ý: Kết quả có thể chưa đầy đủ do giới hạn số trang/số kết quả."
            )
        self.stdout.write(self.style.WARNING(
            "Đây là gợi ý catalog. Chưa chứng minh tương thích chất liệu, "
            "kích thước, vùng in hay file in. Không tự xác minh mapping."
        ))
        self.stdout.write(
            "Không tạo đơn, không lưu DB, không sửa Teeinblue/Shopify, "
            "không làm mới token."
        )
