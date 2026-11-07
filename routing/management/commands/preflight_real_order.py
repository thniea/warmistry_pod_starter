"""Readiness report for actual Shopify provider changes, NO live writes.

Examples:
    python manage.py preflight_real_order --order WIT1001 --provider DREAMSHIP
"""
from django.core.management.base import BaseCommand, CommandError
from pod.models import CustomerOrder
from routing.real_order_preflight import check_order_readiness


class Command(BaseCommand):
    help = "Đối soát các điều kiện trước khi đổi nhà in cho đơn Shopify thật (chỉ đọc)."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Ví dụ WIT1001")
        parser.add_argument("--provider", required=True,
                            choices=["PRINTIFY", "DREAMSHIP", "PRINTWAY"])

    def handle(self, *args, **opts):
        order_ref = opts["order"].strip().lstrip("#")
        if not order_ref or len(order_ref) > 40 or not all(
            char.isalnum() or char in "-_" for char in order_ref
        ):
            raise CommandError("Mã đơn không hợp lệ.")
        order = CustomerOrder.objects.filter(order_number__iexact="#" + order_ref).first()
        if not order:
            order = CustomerOrder.objects.filter(order_number__iexact=order_ref).first()
        if not order:
            raise CommandError(
                "Chưa có đơn trong CustomerOrder. "
                "Shopify Staging chỉ dùng xem trước; không tạo đơn sản xuất từ staging."
            )
        review = check_order_readiness(order, opts["provider"])
        self.stdout.write(
            f"PRE-FLIGHT {review.order_number} → {review.target_code} "
            f"| {review.checked_line_count} dòng"
        )
        for reason in review.blockers:
            self.stdout.write(self.style.WARNING("CHẶN: " + reason))
        for notice in review.notices:
            self.stdout.write("GHI CHÚ: " + notice)
        self.stdout.write(
            self.style.WARNING(
                "TRẠNG THÁI: KHÔNG ĐƯỢC GỬI THẬT. "
                "Không tạo đơn, không ghi DB, không gửi email hoặc tracking."
            )
        )
