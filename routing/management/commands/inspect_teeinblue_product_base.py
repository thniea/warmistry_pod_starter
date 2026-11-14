"""Inspect Teeinblue order schema without printing field values."""
import json

from django.core.management.base import BaseCommand, CommandError

from routing.teeinblue_reconciliation import (
    TeeinblueReconcileError,
    _unwrap,
    normalize_order,
)
from routing.teeinblue_seller import TeeinblueReadError, fetch_order_detail


# Candidates for investigation only. Presence does not validate semantics.
CANDIDATE_FIELDS = (
    "product_base_id", "product_base", "campaign_id", "product_id",
    "variant_id", "print_provider_id", "print_provider", "fulfillment_provider",
)


def summarize_fields(items):
    return {
        field: sum(item.get(field) not in (None, "", [], {}) for item in items)
        for field in CANDIDATE_FIELDS
    }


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

        items = _unwrap(payload).get("line_items")
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise CommandError("Phản hồi thiếu danh sách dòng hàng hợp lệ.")

        self.stdout.write(json.dumps({
            "line_count": len(items),
            "candidate_field_counts": summarize_fields(items),
            "provider_assignment_verified": False,
        }, indent=2))
