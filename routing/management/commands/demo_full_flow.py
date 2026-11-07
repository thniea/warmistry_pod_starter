"""Create an isolated synthetic routing scenario for one-shot MVP testing.

Usage:
  python manage.py demo_full_flow
  python manage.py demo_full_flow --run

Default only seeds. --run simulates changing two ornament lines
from Printify to Dreamship and creates local fake tracking + fake email log.
Never calls any external provider, Shopify, Teeinblue or SMTP API.
"""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from pod.models import (
    CustomerOrder, OrderItem, OrderItemDesign,
    Product, ProductCategory, Workshop, WorkshopCapability,
)
from routing.models import ProviderProductMapping
from routing.services import RoutingError, simulate_dispatch_order


class Command(BaseCommand):
    help = "Khởi tạo và (tùy chọn) chạy một quy trình đổi nhà in hoàn toàn mô phỏng."

    def add_arguments(self, parser):
        parser.add_argument(
            "--run", action="store_true",
            help="Thực hiện gửi, tracking và email chỉ trong database demo",
        )

    @transaction.atomic
    def handle(self, *args, **opts):
        category, _ = ProductCategory.objects.get_or_create(
            code="DEMO-ORNAMENT", defaults={"name": "Ornament – dữ liệu mô phỏng"},
        )
        providers = {}
        for code, label in [
            ("PRINTIFY", "Printify"),
            ("DREAMSHIP", "Dreamship"),
            ("PRINTWAY", "Printway"),
        ]:
            provider, _ = Workshop.objects.get_or_create(
                code=code, defaults={"name": label, "active": True},
            )
            WorkshopCapability.objects.get_or_create(
                workshop=provider, category=category,
            )
            providers[code] = provider

        order, _ = CustomerOrder.objects.get_or_create(
            order_number="DEMO-ROUTE-001",
            defaults={
                "customer_name": "Khách hàng demo (không có thật)",
                "customer_email": "demo@example.test",
                "shipping_address": "Địa chỉ mô phỏng – không giao hàng",
                "total_amount": Decimal("35.98"),
                "currency_code": "USD",
                "financial_status": "SIMULATED_PAID",
                "order_status": "New",
            },
        )
        chosen = {}
        for label, sku, default_id, target_id in [
            ("Ornament Round – demo", "DEMO-ORNAMENT-ROUND", "DEMO-PRINTIFY-ROUND", "DEMO-DREAMSHIP-ROUND"),
            ("Ornament Heart – demo", "DEMO-ORNAMENT-HEART", "DEMO-PRINTIFY-HEART", "DEMO-DREAMSHIP-HEART"),
        ]:
            product, _ = Product.objects.get_or_create(
                sku=sku,
                defaults={"name": label, "category": category},
            )
            item, _ = OrderItem.objects.get_or_create(
                order=order, product=product,
                defaults={
                    "product_name": label, "variant_label": "",
                    "category": category, "quantity": 1,
                    "unit_price": Decimal("17.99"),
                },
            )
            OrderItemDesign.objects.get_or_create(
                item=item,
                defaults={
                    "confirmed": True,
                    "file_valid": True,
                    "file_url": f"https://example.test/fake-artwork/{sku}.png",
                },
            )
            ProviderProductMapping.objects.get_or_create(
                source_sku=sku, source_variant="", provider=providers["PRINTIFY"],
                defaults={
                    "catalog_item_id": default_id,
                    "variant_id": "DEMO-VARIANT",
                    "print_area_key": "front",
                    "is_default": True,
                    "is_verified": True,
                    "notes": "DỮ LIỆU DEMO; không dùng để gửi đơn thật.",
                },
            )
            mapping, _ = ProviderProductMapping.objects.get_or_create(
                source_sku=sku, source_variant="", provider=providers["DREAMSHIP"],
                defaults={
                    "catalog_item_id": target_id,
                    "variant_id": "DEMO-VARIANT",
                    "print_area_key": "front",
                    "is_default": False,
                    "is_verified": True,
                    "notes": "DỮ LIỆU DEMO; không phải mã Catalog thật của Dreamship.",
                },
            )
            chosen[item.pk] = mapping.pk

        self.stdout.write(self.style.SUCCESS(
            "Đã chuẩn bị demo: DEMO-ROUTE-001, 2 dòng Ornament; "
            "Printify mặc định, Dreamship thay thế. KHÔNG dùng đơn Shopify thật."
        ))
        if not opts["run"]:
            self.stdout.write(
                "Mở /routing/ để chọn nhà in và bấm Confirm & Send – MÔ PHỎNG, "
                "hoặc chạy lại với --run để kiểm thử một lần."
            )
            return

        user = get_user_model().objects.filter(
            is_active=True, is_staff=True
        ).order_by("pk").first()
        if not user:
            raise CommandError("Chưa có nhân viên. Tạo tài khoản với createsuperuser.")
        try:
            result = simulate_dispatch_order(order.pk, chosen, user)
        except RoutingError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f"HOÀN THÀNH MÔ PHỎNG: {result['item_count']} dòng → "
            f"{result['fulfillment_count']} Fulfillment của "
            f"{', '.join(result['provider_codes'])}."
        ))
        self.stdout.write(
            "Đã có tracking giả và nhật ký email 'Simulated'; "
            "KHÔNG gửi đơn, không có vận đơn thật, không gửi email khách."
        )
