"""Refresh Shopify staging while the dashboard is closed."""
from time import sleep

from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError
from django.db.models import Exists, OuterRef
from django.utils import timezone

from routing.dashboard_sync import sync_latest
from routing.models import ExternalProviderTracking, PrintifyOrderObservation, PrintifyPilotSubmission
from routing.printify_pilot_production import reconcile_pilot
from routing.provider_api import ProviderProbeError
from routing.provider_tracking import read_tracking
from routing.tracking_email import send_tracking_notifications
from shopify_staging.fulfillment_api import ShopifyFulfillmentReadError


class Command(BaseCommand):
    help = "Đồng bộ Shopify chỉ đọc mỗi phút, kể cả khi đóng dashboard."

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=int, default=60, help="30–3600 giây")
        parser.add_argument("--once", action="store_true", help="Chạy một lần rồi thoát")

    def refresh_printify_tracking(self):
        tracked = PrintifyOrderObservation.objects.filter(
            shop_id=OuterRef("shop_id"),
            provider_order_id=OuterRef("provider_order_id"),
            tracking_count__gt=0,
        )
        submissions = PrintifyPilotSubmission.objects.filter(
            state__in=(
                PrintifyPilotSubmission.SEND_UNKNOWN,
                PrintifyPilotSubmission.SEND_REPORTED,
                PrintifyPilotSubmission.PRODUCTION_CONFIRMED,
            ),
            approved_by__is_superuser=True,
            approved_by__is_active=True,
        ).exclude(provider_order_id="").exclude(
            provider_status__in=("canceled", "cancelled")
        ).filter(~Exists(tracked)).select_related("approved_by").order_by("updated_at", "pk")[:5]
        for submission in submissions:
            try:
                reconcile_pilot(intent_id=submission.intent_id, actor=submission.approved_by)
            except (ProviderProbeError, OperationalError):
                self.stderr.write("Chưa đối soát được tracking Printify; sẽ thử lại.")

    def refresh_external_tracking(self):
        orders = ExternalProviderTracking.objects.select_related("order").order_by("checked_at", "pk")[:5]
        for record in orders:
            try:
                shipments = read_tracking(record.provider, record.remote_id, record.order)
                if shipments:
                    upgraded = {item["number"] for item in shipments if item.get("fulfillment_id")}
                    known = {
                        (item.get("fulfillment_id"), item["number"]): item
                        for item in record.shipments
                        if item.get("fulfillment_id") or item["number"] not in upgraded
                    }
                    known.update({
                        (item.get("fulfillment_id"), item["number"]): item for item in shipments
                    })
                    record.shipments = list(known.values())
                record.save(update_fields=["shipments", "checked_at"])
            except (ProviderProbeError, OperationalError):
                self.stderr.write(f"Chưa cập nhật được tracking {record.provider}.")
                ExternalProviderTracking.objects.filter(pk=record.pk).update(checked_at=timezone.now())

    def handle(self, *args, **options):
        interval = options["interval"]
        if not 30 <= interval <= 3600:
            raise CommandError("--interval phải nằm trong 30–3600 giây.")
        try:
            while True:
                try:
                    sync_latest()
                except (ShopifyFulfillmentReadError, OperationalError) as exc:
                    message = "Đồng bộ Shopify không thành công."
                    if options["once"]:
                        raise CommandError(message) from exc
                    self.stderr.write(f"{timezone.now().isoformat()} {message} Sẽ thử lại.")
                else:
                    self.stdout.write(f"{timezone.now().isoformat()} Đã đồng bộ Shopify.")
                self.refresh_printify_tracking()
                self.refresh_external_tracking()
                try:
                    send_tracking_notifications()
                except (ShopifyFulfillmentReadError, OperationalError):
                    self.stderr.write("Chưa xử lý được thông báo tracking.")
                if options["once"]:
                    return
                sleep(interval)
        except KeyboardInterrupt:
            self.stdout.write("Đã dừng đồng bộ Shopify.")
