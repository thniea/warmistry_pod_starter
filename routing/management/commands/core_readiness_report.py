"""One local batch report covering core modules. No external API or PII."""
from django.core.management.base import BaseCommand
from routing.operations import build_operations_dashboard
from routing.mapping_quality import build_mapping_quality


class Command(BaseCommand):
    help = "Tổng hợp QA cốt lõi Warmistry POD (đọc SQLite, không API)."

    def handle(self, *args, **options):
        ops = build_operations_dashboard()
        quality = build_mapping_quality(max_lines=500)
        self.stdout.write("WARMISTRY POD CORE READINESS - READ ONLY")
        self.stdout.write(f"Shopify sample: {ops['scope']}/{ops['sample_limit']}")
        self.stdout.write(f"Fulfilled/tracking: {ops['blocked']}")
        self.stdout.write(
            f"Missing snapshot: {ops['missing_snapshot']}; Stale: {ops['stale_snapshot']}"
        )
        self.stdout.write(
            f"SKU combinations: {quality['combinations']}; "
            f"Mapped: {quality['configured']}/{quality['total_cells']}; "
            f"Needs review: {quality['needs_review']}"
        )
        self.stdout.write("Artwork: local upload preflight, no downloaded URLs")
        self.stdout.write("Routing: manual review only; no automatic selection")
        self.stdout.write("Providers: three offline preview adapters")
        self.stdout.write("LIVE ORDER CREATE/CANCEL/SHOPIFY UPDATE: DISABLED")
