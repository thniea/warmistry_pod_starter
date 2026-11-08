"""Read-only local quality audit and optional single-record vendor catalog probe."""
from django.core.management.base import BaseCommand, CommandError
from routing.mapping_quality import assess_mapping, inspect_mapping_catalog_readonly
from routing.models import ProviderProductMapping
from routing.provider_api import ProviderProbeError

class Command(BaseCommand):
    help = "Rà soát tất cả mapping nội bộ; --online chỉ đọc catalog cho đúng 1 mapping."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--sku", default="")
        parser.add_argument("--provider", default="", choices=(
            "", "PRINTIFY", "DREAMSHIP", "PRINTWAY",
        ))
        parser.add_argument("--mapping-id", type=int, default=None)
        parser.add_argument("--online", action="store_true")

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 200:
            raise CommandError("--limit phải từ 1 đến 200.")
        mapping_id = options["mapping_id"]
        if options["online"] and mapping_id is None:
            raise CommandError("--online bắt buộc --mapping-id để tránh gọi API hàng loạt.")
        if mapping_id is not None and mapping_id < 1:
            raise CommandError("--mapping-id không hợp lệ.")
        sku = options["sku"].strip()
        if sku and (len(sku) > 150 or any(ord(c) < 32 for c in sku)):
            raise CommandError("SKU không hợp lệ.")
        query = ProviderProductMapping.objects.select_related("provider").order_by(
            "source_sku", "source_variant", "provider__code", "pk",
        )
        if options["provider"]:
            query = query.filter(provider__code=options["provider"])
        if sku:
            query = query.filter(source_sku=sku)
        if mapping_id is not None:
            query = query.filter(pk=mapping_id)
        items = list(query[:limit])
        if mapping_id is not None and not items:
            raise CommandError("Không tìm thấy mapping phù hợp.")
        self.stdout.write(f"Đã rà soát {len(items)} mapping đã lưu trong SQLite.")
        for mapping in items:
            quality = assess_mapping(mapping, mapping.provider.code)
            self.stdout.write(
                f"  ID={mapping.pk} | SKU={mapping.source_sku} | "
                f"Variant={mapping.source_variant or '-'} | "
                f"Provider={mapping.provider.code} | {quality['label']}"
            )
            for issue in quality["issues"]:
                self.stdout.write(f"    - {issue}")
        if options["online"]:
            try:
                remote = inspect_mapping_catalog_readonly(items[0])
            except ProviderProbeError as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(self.style.SUCCESS(
                f"CATALOG READ ONLY: {remote['provider']} | {remote['status']}"
            ))
            self.stdout.write(
                f"Product: {remote['product']} | Variant: {remote['variant']} "
                f"| Nhà in: {remote['provider_title']}"
            )
            self.stdout.write("US shipping profile: " + str(remote["us_shipping_listed"]))
            self.stdout.write(
                "Print areas: " + (", ".join(remote["print_areas"]) or "chưa có dữ liệu")
            )
            for item in remote["size_measurements"][:15]:
                self.stdout.write(
                    f"Size: {item['size']} | {item['measure']} "
                    f"{item['value']} {item['unit']}"
                )
            for note in remote["notes"]:
                self.stdout.write("Cần đối soát: " + note)
        self.stdout.write(self.style.WARNING(
            "CHỈ XEM CATALOG: không bật verified, không lưu DB, không gửi đơn."
        ))
