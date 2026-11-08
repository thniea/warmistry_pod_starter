"""One command to audit many locally synced Shopify orders, zero remote writes."""
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from routing.audit import build_batch_audit, write_batch_csv

class Command(BaseCommand):
    help = "Audit trạng thái/mapping Shopify Staging hàng loạt, chỉ đọc SQLite."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--csv", default="")

    def handle(self, *args, **options):
        try:
            report = build_batch_audit(options["limit"])
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"AUDIT: {report['count']} đơn / {report['line_count']} dòng; "
            "không có đơn nào được duyệt gửi thật."
        )
        for status in report["counts"]:
            self.stdout.write(f"  {status['code']}: {status['count']} - {status['label']}")
        for order in report["orders"]:
            self.stdout.write(
                f"  {order['name']}: {order['state']}, "
                f"Shopify={order['fulfillment']}, lines={order['line_count']}"
            )
        if options["csv"]:
            path = Path(options["csv"])
            try:
                with path.open("w", newline="", encoding="utf-8-sig") as file:
                    write_batch_csv(report, file)
            except OSError as exc:
                raise CommandError("Không thể ghi CSV theo đường dẫn đã cung cấp.") from exc
            self.stdout.write(self.style.SUCCESS(f"Đã xuất CSV: {path}"))
        self.stdout.write(self.style.WARNING(
            "READ ONLY - không gọi API, không tạo fulfillment, email hoặc tracking."
        ))
