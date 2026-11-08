"""Check real Shopify shipment and fulfillment-order statuses safely.

Examples:
  python manage.py inspect_shopify_fulfillment --order WIT1001
  python manage.py inspect_shopify_fulfillment --order WIT1001 --save

Reads Order.status + completed Fulfillments using read_orders.
Attempts fulfillmentOrders separately and degrades to UNAVAILABLE if the
app lacks read_merchant_managed_fulfillment_orders / read_third_party...
NEVER interprets UNFULFILLED as proof that Teeinblue has not sent to printer.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shopify_staging.fulfillment_api import (
    ShopifyFulfillmentReadError, get_fulfillment_snapshot
)
from shopify_staging.models import ShopifyOrderStaging, ShopifyFulfillmentSnapshot


class Command(BaseCommand):
    help = "Đọc trạng thái Fulfillment đơn Shopify, không truy vấn dữ liệu cá nhân."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Ví dụ WIT1001")
        parser.add_argument("--save", action="store_true",
                            help="Lưu trạng thái kiểm tra vào bảng Snapshot của Django")

    def handle(self, *args, **opts):
        code = opts["order"].strip().lstrip("#")
        if not code or len(code) > 40 or not all(
            ch.isalnum() or ch in "-_" for ch in code
        ):
            raise CommandError("Mã đơn Shopify không hợp lệ.")
        stage = ShopifyOrderStaging.objects.filter(order_name__iexact="#" + code).first()
        if not stage:
            stage = ShopifyOrderStaging.objects.filter(order_name__iexact=code).first()
        if not stage:
            raise CommandError(
                "Đơn chưa có Shopify Staging. "
                "Hãy chạy sync_shopify_recent --limit 100 --save hoặc sync_shopify_order."
            )
        try:
            info = get_fulfillment_snapshot(stage.shopify_order_gid)
        except ShopifyFulfillmentReadError as exc:
            raise CommandError(str(exc)) from exc
        if info["name"] != stage.order_name:
            raise CommandError("Mã đơn Shopify không trùng với bản staging; dừng để đối soát.")
        self.stdout.write(f"SHOPIFY FULFILLMENT STATUS: {stage.order_name}")
        self.stdout.write("Thanh toán: " + info["financial_status"])
        self.stdout.write("Trạng thái Shopify: " + info["fulfillment_status"])
        self.stdout.write(f"Fulfillments đã tạo: {info['fulfillment_count']}")
        self.stdout.write(f"Mã tracking hiện có: {info['tracking_count']} (không hiển thị mã)")
        self.stdout.write("Quyền đọc Fulfillment Orders: " + info["fulfillment_order_access"])
        for item in info["fulfillment_orders"]:
            self.stdout.write(
                "  FulfillmentOrder: " + item["status"] +
                " | Request: " + item["request_status"] +
                " | Location: " + item["location"]
            )
        if info["fulfillment_order_access"] != "ACCESSIBLE_PARTIAL_SCOPE":
            self.stdout.write(self.style.WARNING(
                "Không có hoặc chưa đủ quyền đọc Fulfillment Orders. "
                "Cần kiểm tra read_merchant_managed_fulfillment_orders, "
                "read_third_party_fulfillment_orders."
            ))
        if (info["fulfillment_count"] or
                info["fulfillment_status"] not in ("UNFULFILLED", "NOT_FULFILLED")):
            self.stdout.write(self.style.WARNING(
                "Đơn có Fulfillment hoặc trạng thái không phải UNFULFILLED: "
                "không tự động gửi xưởng."
            ))
        self.stdout.write(self.style.WARNING(
            "CHÚ Ý: Shopify UNFULFILLED/UNSUBMITTED không chứng minh Teeinblue "
            "chưa gửi lệnh sản xuất. Cần nhân viên kiểm tra nhà in gốc."
        ))
        if not opts["save"]:
            self.stdout.write("DRY RUN: chưa lưu SQLite, không thay đổi Shopify.")
            return

        with transaction.atomic():
            ShopifyFulfillmentSnapshot.objects.update_or_create(
                order=stage,
                defaults={
                    "financial_status": info["financial_status"],
                    "fulfillment_status": info["fulfillment_status"],
                    "fulfillment_count": info["fulfillment_count"],
                    "tracking_count": info["tracking_count"],
                    "fulfillment_statuses": info["fulfillment_statuses"],
                    "fulfillment_order_access": info["fulfillment_order_access"],
                    "fulfillment_orders": info["fulfillment_orders"],
                },
            )
            # Keep the staging status consistent with the verified snapshot.
            stage.financial_status = info["financial_status"]
            stage.fulfillment_status = info["fulfillment_status"]
            stage.save(update_fields=[
                "financial_status", "fulfillment_status", "last_synced_at"
            ])
        self.stdout.write(self.style.SUCCESS(
            "Đã lưu snapshot trạng thái KHÔNG CÓ PII vào SQLite. "
            "Chưa gửi đơn, chưa cập nhật tracking hay email."
        ))
