"""Safely compare Printify US shipping methods for a specific variant.

Example:
python manage.py inspect_printify_shipping_methods --blueprint-id 2769 --provider-id 39 --variant-id 407765

Only GET official Printify v2 Shipping. Does not send orders.
"""
from django.core.management.base import BaseCommand, CommandError
from routing.printify_shipping_v2 import inspect_printify_shipping_methods
from routing.provider_api import ProviderProbeError


class Command(BaseCommand):
    help = "So sánh Economy/Standard/Priority/Express đến Mỹ (chỉ đọc)."

    def add_arguments(self, parser):
        parser.add_argument("--blueprint-id", required=True)
        parser.add_argument("--provider-id", required=True)
        parser.add_argument("--variant-id", required=True)

    def handle(self, *args, **opts):
        try:
            result = inspect_printify_shipping_methods(
                opts["blueprint_id"], opts["provider_id"], opts["variant_id"]
            )
        except ProviderProbeError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            "PRINTIFY V2 US SHIPPING METHODS – ĐÃ ĐỐI CHIẾU API (GET ONLY)"
        ))
        self.stdout.write(
            f"Blueprint {result['blueprint_id']} / Provider {result['provider_id']}"
            f" / Variant {result['variant_id']}"
        )
        for item in result["methods"]:
            self.stdout.write(
                f"{item['method'].upper()}: {item['status']}"
            )
            for rate in item["rates"]:
                start, end = rate["handling_from"], rate["handling_to"]
                time = (
                    f"{start}-{end} ngày (API handlingTime)"
                    if start is not None and end is not None
                    else "Không có đủ thông tin"
                )
                self.stdout.write(
                    f"  US: First {rate['first_item']}; Additional "
                    f"{rate['additional_item']}; HandlingTime {time}"
                )
        self.stdout.write(self.style.WARNING(
            "Đây là bảng giá trong Catalog, KHÔNG phải báo giá/order thật, "
            "không xác nhận kích thước/chất liệu/file in hoặc cam kết giao hàng."
        ))
        self.stdout.write(
            "CHỈ GET: không tạo đơn, không thay Shopify/Teeinblue, "
            "không ghi DB hoặc in API Key."
        )
