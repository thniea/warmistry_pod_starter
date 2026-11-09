"""Print provider adapter contracts for synthetic DEMO-ROUTE only."""
import json
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from pod.models import CustomerOrder
from routing.dry_run_payload import build_demo_payload_preview, demo_default_selections
from routing.provider_adapters import build_provider_contract_previews
from routing.services import RoutingError


class Command(BaseCommand):
    help = "Xem Printify, Dreamship, Printway contract preview (không gửi đơn)."

    def add_arguments(self, parser):
        parser.add_argument("--order", default="DEMO-ROUTE-001")
        parser.add_argument("--output", default="")

    def handle(self, *args, **opts):
        reference = opts["order"].strip()
        if not reference.startswith("DEMO-ROUTE-"):
            raise CommandError("Chỉ chấp nhận đơn DEMO-ROUTE-*.")
        order = CustomerOrder.objects.filter(order_number=reference).first()
        if order is None:
            raise CommandError("Chưa có demo; chạy python manage.py demo_full_flow (không --run).")
        try:
            neutral = build_demo_payload_preview(order, demo_default_selections(order))
            result = build_provider_contract_previews(neutral)
        except RoutingError as exc:
            raise CommandError(str(exc)) from exc
        document = json.dumps(result, ensure_ascii=False, indent=2)
        if opts["output"]:
            path = Path(opts["output"])
            try:
                with path.open("w", encoding="utf-8") as stream:
                    stream.write(document + "\n")
            except OSError as exc:
                raise CommandError("Không thể ghi JSON preview.") from exc
            self.stdout.write(self.style.SUCCESS("Đã xuất JSON nội bộ: " + str(path)))
        else:
            self.stdout.write(document)
        self.stdout.write(self.style.WARNING(
            "ĐÃ KHÓA MỌI LIVE API WRITE. Đây chỉ là khung dữ liệu, "
            "không có thông tin khách/file in, không được phép gửi xưởng."
        ))
