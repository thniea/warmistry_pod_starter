"""Inspect Teeinblue order schema without printing field values."""
import json

from django.core.management.base import BaseCommand, CommandError

from routing.teeinblue_reconciliation import (
    TeeinblueReconcileError,
    _unwrap,
    normalize_order,
)
from routing.teeinblue_seller import TeeinblueReadError, fetch_order_detail


from routing.product_base_diagnostics import summarize_fields, inspect_payload


class Command(BaseCommand):
    help = "Count candidate Product Base and provider fields in one Teeinblue order."

    def add_arguments(self, parser):
        parser.add_argument("order_id", help="Internal numeric Teeinblue order ID")

    def handle(self, *args, **options):
        order_id = options["order_id"]
        try:
            payload = fetch_order_detail(order_id, include_customization=True)
            evidence = normalize_order(payload)
        except (TeeinblueReadError, TeeinblueReconcileError) as exc:
            raise CommandError(str(exc)) from exc

        if evidence["teeinblue_order_id"] != order_id.strip():
            raise CommandError("ID phản hồi không khớp ID nội bộ được yêu cầu.")

        try:
            report = inspect_payload(payload)
        except TeeinblueReconcileError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(report, indent=2))
