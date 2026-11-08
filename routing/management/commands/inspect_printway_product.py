"""Inspect Printway candidate code and variant/print areas.

The provider uses POST /products/detail as a read-only product lookup.
This NEVER calls a create order API.
"""
from django.core.management.base import BaseCommand, CommandError

from routing.printway_product_detail import inspect_printway_product
from routing.provider_api import ProviderProbeError


class Command(BaseCommand):
    help = "Xem Product Code, Variant, SKU và Print Area Printway (KHÔNG tạo đơn)."

    def add_arguments(self, parser):
        parser.add_argument("--code", required=True, help="VD CSSGO, HGSC, SGSO")

    def handle(self, *args, **options):
        try:
            result = inspect_printway_product(options["code"])
        except ProviderProbeError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            "PRINTWAY PRODUCT DETAIL – ĐÃ ĐỌC THÀNH CÔNG (KHÔNG TẠO ĐƠN)"
        ))
        self.stdout.write(
            f"Product Code: {result['code']} | {result['name']} "
            f"| Tổng biến thể: {result['variant_count']}"
        )
        for i, variant in enumerate(result["variants"], 1):
            self.stdout.write(
                f"  [{i}] {variant['variant_title']} "
                f"| Variant ID: {variant['variant_id']} "
                f"| SKU Printway: {variant['item_sku']} "
                f"| Availability: {variant['availability']}"
            )
            if variant["attributes"]:
                self.stdout.write("      Attributes: " + ", ".join(variant["attributes"]))
            for loc in variant["locations"]:
                self.stdout.write(
                    f"      Location: {loc['name']} "
                    f"| Made in: {loc['made_in_location']} "
                    f"| Product location: {', '.join(loc['product_locations'])}"
                )
                for area in loc["areas"]:
                    self.stdout.write(
                        f"        Print area: {area['key']} ({area['name']}) | "
                        f"Artwork width={area['width']} height={area['height']} "
                        f"| Resolution={area['resolution']} "
                        f"| Format={area['file_format']}"
                    )
        if result["truncated"]:
            self.stdout.write("Chỉ hiển thị 60 biến thể đầu tiên.")
        self.stdout.write(self.style.WARNING(
            "CHƯA XÁC MINH MAPPING: cần đối chiếu vật liệu Glass/Ceramic, "
            "kích thước thật (không suy ra từ kích thước print area), "
            "vùng in, thiết kế và khả năng giao Mỹ."
        ))
        self.stdout.write(
            "POST /products/detail là truy vấn CHỈ ĐỌC danh mục. "
            "KHÔNG tạo/hủy đơn, KHÔNG thay đổi webhook, token hoặc SQLite."
        )
