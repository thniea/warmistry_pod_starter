"""Inspect one exact Printify Blueprint/Provider/Variant for US shipping (GET only).

Usage:
 python manage.py inspect_printify_readiness --blueprint-id 1611 --provider-id 332 --variant-id 112437
"""
from django.core.management.base import BaseCommand, CommandError
from routing.printify_readiness import inspect_printify_variant_readiness
from routing.provider_api import ProviderProbeError


class Command(BaseCommand):
    help = "Rà soát kích thước và shipping Mỹ của Printify Variant, CHỈ GET."

    def add_arguments(self, parser):
        parser.add_argument("--blueprint-id", required=True)
        parser.add_argument("--provider-id", required=True)
        parser.add_argument("--variant-id", required=True)

    def handle(self, *args, **opts):
        try:
            result = inspect_printify_variant_readiness(
                opts["blueprint_id"], opts["provider_id"], opts["variant_id"],
            )
        except ProviderProbeError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            "PRINTIFY READINESS – ĐÃ ĐỌC CATALOG/SHIPPING (KHÔNG TẠO ĐƠN)"
        ))
        self.stdout.write(
            f"Blueprint {result['blueprint_id']}: {result['blueprint_title']}"
        )
        self.stdout.write(
            f"Print Provider {result['provider_id']}: {result['provider_title']}"
        )
        self.stdout.write(
            f"Variant {result['variant_id']}: {result['variant_title']}"
        )
        if result["size_guide_has_values"]:
            self.stdout.write(
                "Size guide sizes: "
                + (", ".join(result["size_guide_sizes"]) or "-")
            )
            self.stdout.write(
                "Size guide types: "
                + (", ".join(result["size_guide_types"]) or "-")
            )
            if result["size_guide_measurements"]:
                self.stdout.write("Kích thước thành phẩm theo Size Guide Printify:")
                for measure in result["size_guide_measurements"]:
                    self.stdout.write(
                        f"  {measure['size']} | {measure['measure']}: "
                        f"{measure['value']} {measure['unit']}"
                    )
            else:
                self.stdout.write(
                    "Size Guide có nhãn nhưng không có số đo đọc được từ API. "
                    "Không được suy đoán kích thước."
                )
        else:
            self.stdout.write(
                "Size guide: Printify không cung cấp thông số; "
                "One Size không thể suy ra là 3×3 inch."
            )
        self.stdout.write(
            f"Shipping profiles cho Variant: "
            f"{result['matching_shipping_profiles']}"
        )
        self.stdout.write(
            "Có liệt kê giao US trong shipping profiles: "
            + ("YES" if result["us_shipping_listed"] else "NO / CHƯA XÁC MINH")
        )
        for profile in result["us_shipping_profiles"]:
            self.stdout.write(
                "  US shipping: First item "
                + profile["first_item"]
                + " | Additional item "
                + profile["additional_item"]
            )
        self.stdout.write(
            "Handling time trong API: "
            + (result["handling_time"] or "không có")
            + " "
            + (result["handling_unit"] or "")
        )
        self.stdout.write(self.style.WARNING(
            "Shipping profile US chỉ là thông tin Catalog; không đảm bảo "
            "nhận sản xuất, thời gian giao thực tế hoặc artwork hợp lệ. "
            "Phải xác minh chất liệu và kích thước 3×3 với nhà in."
        ))
        self.stdout.write(
            "CHỈ GET Catalog; KHÔNG gửi đơn, không đổi Shopify/Printify/"
            "Teeinblue, không lưu DB, không in token."
        )
