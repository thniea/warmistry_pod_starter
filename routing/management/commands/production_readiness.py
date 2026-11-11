"""Offline production foundation diagnostic. No API requests or secrets."""
from django.core.management.base import BaseCommand, CommandError
from routing.production_readiness import build_production_readiness, connector_inventory
from shopify_staging.models import ShopifyOrderStaging

class Command(BaseCommand):
    help = "Check production readiness locally; never authorizes Send."

    def add_arguments(self, parser):
        parser.add_argument("--order-id", type=int, default=None)

    def handle(self, *args, **opts):
        self.stdout.write("WARMISTRY PRODUCTION FOUNDATION — READ ONLY")
        for c in connector_inventory():
            self.stdout.write(
                f"  {c['provider']}: "
                f"{'VARIABLES_SET' if c['configured_locally'] else 'NOT_CONFIGURED'}; "
                "AUTH_NOT_VERIFIED; LIVE_WRITES_BLOCKED"
            )
        if opts["order_id"] is not None:
            if opts["order_id"] <= 0:
                raise CommandError("ID không hợp lệ.")
            order = ShopifyOrderStaging.objects.filter(pk=opts["order_id"]).first()
            if order is None:
                raise CommandError("Không tìm thấy đơn Shopify Staging.")
            report = build_production_readiness(order)
            self.stdout.write(
                f"{report['order_name']} | {report['state']} | "
                f"{report['line_count']} lines | {len(report['blockers'])} blockers"
            )
            for gate in report["blockers"]:
                self.stdout.write("  BLOCKED " + gate["code"])
        self.stdout.write(
            "Manual Teeinblue send is not proof of no dispatch. "
            "Provider CREATE/CANCEL and Shopify writes remain DISABLED."
        )
