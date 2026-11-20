from django.core.management.base import BaseCommand, CommandError

from routing.provider_api import ProviderProbeError
from routing.provider_tracking import read_tracking, register_tracking
from shopify_staging.models import ShopifyOrderStaging


class Command(BaseCommand):
    help = "Verify a provider order and optionally register it for background tracking."

    def add_arguments(self, parser):
        parser.add_argument("--provider", choices=("DREAMSHIP", "PRINTWAY"), required=True)
        parser.add_argument("--remote-id", required=True)
        parser.add_argument("--order", required=True, help="Warmistry Shopify order name")
        parser.add_argument("--save", action="store_true")

    def handle(self, *args, **options):
        order_name = "#" + options["order"].lstrip("#")
        try:
            order = ShopifyOrderStaging.objects.get(order_name=order_name)
            provider = options["provider"]
            remote_id = options["remote_id"]
            if options["save"]:
                shipments = register_tracking(provider, remote_id, order).shipments
            else:
                shipments = read_tracking(provider, remote_id, order)
        except (ShopifyOrderStaging.DoesNotExist, ShopifyOrderStaging.MultipleObjectsReturned, ProviderProbeError) as exc:
            raise CommandError("Chưa xác minh được liên kết nhà in với đơn Warmistry.") from exc
        self.stdout.write(f"{provider} · {order_name} · {len(shipments)} mã tracking")
