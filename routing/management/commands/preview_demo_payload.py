"""Print/export synthetic payload without any external API or DB write."""
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from pod.models import CustomerOrder
from routing.dry_run_payload import build_demo_payload_preview, demo_default_selections
from routing.services import RoutingError


class Command(BaseCommand):
    help = "Xem payload nội bộ của DEMO-ROUTE-001. KHÔNG gửi nhà in."

    def add_arguments(self, parser):
        parser.add_argument("--order", default="DEMO-ROUTE-001")
        parser.add_argument("--output", default="")

    def handle(self, *args, **options):
        code = options["order"].strip()
        if not code.startswith("DEMO-ROUTE-"):
            raise CommandError("Chỉ chấp nhận mã DEMO-ROUTE-*.")
        try:
            order = CustomerOrder.objects.get(order_number=code)
        except CustomerOrder.DoesNotExist as exc:
            raise CommandError(
                "Chưa có demo, chạy python manage.py demo_full_flow (không --run)."
            ) from exc
        try:
            preview = build_demo_payload_preview(order, demo_default_selections(order))
        except RoutingError as exc:
            raise CommandError(str(exc)) from exc
        document = json.dumps(preview, ensure_ascii=False, indent=2)
        if options["output"]:
            path = Path(options["output"])
            try:
                with path.open("w", encoding="utf-8") as stream:
                    stream.write(document + "\n")
            except OSError as exc:
                raise CommandError("Không thể ghi file JSON preview.") from exc
            self.stdout.write(self.style.SUCCESS("Đã xuất JSON giả: " + str(path)))
        else:
            self.stdout.write(document)
        self.stdout.write(self.style.WARNING(
            "PREVIEW NỘI BỘ, KHÔNG PHẢI PROVIDER API JSON. "
            "Không có người nhận, file in, API write hoặc thay đổi database."
        ))
