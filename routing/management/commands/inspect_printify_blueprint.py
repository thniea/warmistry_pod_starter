"""Printify blueprint provider and variant inspector (GET only)."""
from django.core.management.base import BaseCommand, CommandError
from routing.printify_catalog import inspect_blueprint
from routing.provider_api import ProviderProbeError


class Command(BaseCommand):
    help = "Xem nhà in và biến thể của một Printify Blueprint; chỉ GET."

    def add_arguments(self, parser):
        parser.add_argument("--blueprint-id", required=True)
        parser.add_argument("--provider-id", default=None)

    def handle(self, *args, **options):
        try:
            result = inspect_blueprint(
                options["blueprint_id"], provider_id=options["provider_id"]
            )
        except ProviderProbeError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f"PRINTIFY BLUEPRINT {result['blueprint_id']}: {result['title']}"
        ))
        self.stdout.write(
            f"Brand: {result['brand']} | Model: {result['model']}"
        )
        self.stdout.write("Print Providers (trong Blueprint):")
        for p in result["providers"]:
            self.stdout.write(f"  Provider ID: {p['id']} | {p['title']}")
        if result["provider_id"] is not None:
            self.stdout.write(
                f"Biến thể từ provider {result['provider_id']} (tối đa 50):"
            )
            for v in result["variants"]:
                self.stdout.write(
                    f"  Variant ID: {v['id']} | {v['title']} "
                    f"| Options: {v['options']} | Stock: {v['in_stock']}"
                )
        self.stdout.write(self.style.WARNING(
            "Chưa xác minh vật liệu, size, print areas, shipping Mỹ hoặc file in. "
            "Không tự đưa vào mapping, KHÔNG tạo đơn."
        ))
