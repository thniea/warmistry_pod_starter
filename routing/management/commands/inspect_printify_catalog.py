"""List Printify blueprint candidates by keyword, read-only."""
from django.core.management.base import BaseCommand, CommandError
from routing.printify_catalog import search_blueprints
from routing.provider_api import ProviderProbeError


class Command(BaseCommand):
    help = "Tìm Printify Catalog Blueprint theo từ khóa. KHÔNG gửi đơn."

    def add_arguments(self, parser):
        parser.add_argument("--keyword", required=True)
        parser.add_argument("--max-matches", type=int, default=20)

    def handle(self, *args, **options):
        try:
            result = search_blueprints(
                options["keyword"], max_matches=options["max_matches"]
            )
        except ProviderProbeError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS("PRINTIFY CATALOG – ĐỌC THÀNH CÔNG"))
        self.stdout.write(
            f"Từ khóa: {result['keyword']} | Blueprints đã đọc: "
            f"{result['blueprints_in_response']} | Tìm thấy: {len(result['matches'])}"
        )
        for item in result["matches"]:
            self.stdout.write(
                f"Blueprint ID: {item['blueprint_id']} | {item['title']} "
                f"| Brand: {item['brand']} | Model: {item['model']}"
            )
        if result["may_have_more"]:
            self.stdout.write("Có thể còn kết quả khác do giới hạn hiển thị.")
        self.stdout.write(self.style.WARNING(
            "Blueprint chưa phải đơn hàng hay sản phẩm đã xuất bản trong shop. "
            "CHỈ ĐỌC; không xác minh mapping, không tạo đơn."
        ))
