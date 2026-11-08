"""Review recently staged paid/unfulfilled Shopify orders, without dispatch.

Usage:
  python manage.py refresh_shopify_review_queue --limit 20
  python manage.py refresh_shopify_review_queue --limit 20 --save

This audits candidate orders, not orders approved for production.
Only Shopify is queried, no customer PII, no provider sends, no Shopify writes.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shopify_staging.fulfillment_api import (
    ShopifyFulfillmentReadError,
    get_fulfillment_snapshot,
)
from shopify_staging.models import (
    ShopifyOrderStaging,
    ShopifyFulfillmentSnapshot,
)


class Command(BaseCommand):
    help = "Rà soát các đơn Shopify PAID/UNFULFILLED đã có trong staging (chỉ đọc)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit", type=int, default=20,
            help="Tối đa 1-30 đơn cần kiểm tra",
        )
        parser.add_argument(
            "--save", action="store_true",
            help="Lưu snapshot trạng thái và cập nhật staging, không đổi Shopify",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 30:
            raise CommandError("--limit phải nằm trong khoảng 1-30.")
        candidates = list(
            ShopifyOrderStaging.objects.filter(
                financial_status="PAID",
                fulfillment_status="UNFULFILLED",
            ).order_by("-last_synced_at", "-pk")[:limit]
        )
        self.stdout.write(
            f"SHOPIFY REVIEW QUEUE: {len(candidates)} ứng viên PAID/UNFULFILLED "
            "trong Staging."
        )
        if not candidates:
            self.stdout.write(
                "Không có ứng viên trong Staging; hãy đồng bộ các đơn mới "
                "bằng sync_shopify_recent --limit 100 --save."
            )
            return

        confirmed = 0
        skipped = 0
        errors = 0
        for stage in candidates:
            try:
                info = get_fulfillment_snapshot(stage.shopify_order_gid)
            except ShopifyFulfillmentReadError:
                errors += 1
                self.stdout.write(
                    self.style.WARNING(
                        f"- {stage.order_name}: lỗi đọc Shopify (không in response)."
                    )
                )
                continue
            if info.get("name") != stage.order_name:
                errors += 1
                self.stdout.write(
                    self.style.WARNING(
                        f"- {stage.order_name}: mã đơn trả về không trùng; bỏ qua."
                    )
                )
                continue
            candidate_now = (
                info["financial_status"] == "PAID"
                and info["fulfillment_status"] == "UNFULFILLED"
                and info["fulfillment_count"] == 0
                and info["tracking_count"] == 0
            )
            if candidate_now:
                confirmed += 1
                result = "CẦN NHÂN VIÊN XÁC MINH XƯỞNG GỐC"
            else:
                skipped += 1
                result = "KHÔNG XẾP VÀO HÀNG CHỜ ĐỔI XƯỞNG"
            self.stdout.write(
                f"- {stage.order_name}: payment={info['financial_status']}, "
                f"fulfillment={info['fulfillment_status']}, "
                f"records={info['fulfillment_count']}, "
                f"tracking={info['tracking_count']}, "
                f"fulfillment_orders={info['fulfillment_order_access']} → {result}"
            )
            if options["save"]:
                with transaction.atomic():
                    locked = ShopifyOrderStaging.objects.select_for_update().get(
                        pk=stage.pk
                    )
                    ShopifyFulfillmentSnapshot.objects.update_or_create(
                        order=locked,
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
                    locked.financial_status = info["financial_status"]
                    locked.fulfillment_status = info["fulfillment_status"]
                    locked.save(update_fields=[
                        "financial_status", "fulfillment_status", "last_synced_at",
                    ])
        self.stdout.write(
            f"TỔNG KẾT: cần nhân viên kiểm tra={confirmed}; "
            f"không còn phù hợp={skipped}; lỗi đối chiếu={errors}."
        )
        if options["save"]:
            self.stdout.write(self.style.SUCCESS(
                "Đã cập nhật snapshot trong Django. "
                "KHÔNG thay đổi Shopify, không gửi nhà in hoặc email."
            ))
        else:
            self.stdout.write(
                "DRY RUN: chưa lưu SQLite. Thêm --save sau khi kiểm tra."
            )
        self.stdout.write(self.style.WARNING(
            "QUAN TRỌNG: PAID/UNFULFILLED chỉ là ứng viên rà soát; "
            "KHÔNG chứng minh Teeinblue chưa gửi lệnh sản xuất. "
            "Không tự động gửi hoặc hủy nhà in."
        ))
