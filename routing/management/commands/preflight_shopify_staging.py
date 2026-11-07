"""Preflight the Shopify order snapshot without importing personal data.

Example: python manage.py preflight_shopify_staging --order WIT1001
"""
from django.core.management.base import BaseCommand, CommandError
from shopify_staging.models import ShopifyOrderStaging


class Command(BaseCommand):
    help = "Đánh giá đơn Shopify trong Staging trước khi chuyển nhà in (chỉ đọc)."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True)

    def handle(self, *args, **opts):
        code = opts["order"].strip().lstrip("#")
        if not code or len(code) > 40 or not all(
            c.isalnum() or c in "-_" for c in code
        ):
            raise CommandError("Mã đơn không hợp lệ.")
        order = ShopifyOrderStaging.objects.filter(order_name__iexact="#" + code).first()
        if not order:
            order = ShopifyOrderStaging.objects.filter(order_name__iexact=code).first()
        if not order:
            raise CommandError("Đơn chưa có trong staging; dùng sync_shopify_recent --save.")
        lines = list(order.lines.all())
        self.stdout.write(f"ĐỐI SOÁT SHOPIFY STAGING: {order.order_name}")
        self.stdout.write(f"Số dòng: {len(lines)}")
        self.stdout.write(f"Thanh toán: {order.financial_status}")
        self.stdout.write(f"Fulfillment Shopify: {order.fulfillment_status}")
        self.stdout.write(f"Dòng có link thiết kế: {sum(bool(x.design_url) for x in lines)}/{len(lines)}")
        self.stdout.write(f"Dòng có SKU Teeinblue: {sum(bool(x.fulfilled_sku) for x in lines)}/{len(lines)}")
        if order.fulfillment_status.upper() not in ("UNFULFILLED", "NOT_FULFILLED"):
            self.stdout.write(self.style.WARNING(
                "CHẶN: đơn đã có trạng thái Fulfillment hoặc trạng thái chưa xác minh."
            ))
        else:
            self.stdout.write(self.style.WARNING(
                "CHƯA ĐỦ ĐIỀU KIỆN: Shopify UNFULFILLED không chứng minh nhà in gốc chưa nhận đơn."
            ))
        self.stdout.write(
            "CHƯA GỬI THẬT: cần API Teeinblue để xác minh provider gốc, "
            "tình trạng sản xuất/hủy và kiểm tra mapping, file in, địa chỉ."
        )
        self.stdout.write(
            "Chỉ đọc staging: không in thông tin cá nhân, không tạo đơn nhà in."
        )
