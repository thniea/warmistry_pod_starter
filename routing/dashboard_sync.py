"""Explicit bounded read-only Shopify refresh; no supplier writes."""
from io import StringIO
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models.deletion import ProtectedError
from django.db import IntegrityError
from django.utils import timezone
from shopify_staging.models import ShopifyOrderStaging
from shopify_staging.fulfillment_api import ShopifyFulfillmentReadError
from shopify_staging.snapshot_service import read_and_save_snapshot
from .audit import classify_staging_order
from .operations import MAX_STAGING_ORDERS

BATCH_LIMIT = 5


def sync_latest(*, limit=100):
    # Shared existing command; dashboard mode never deletes historical lines.
    out = StringIO()
    try:
        call_command("sync_shopify_recent", limit=limit, save=True,
                     preserve_history=True, stdout=out, stderr=out)
    except (CommandError, ProtectedError, IntegrityError):
        raise ShopifyFulfillmentReadError(
            "Không đồng bộ được Shopify; kiểm tra API hoặc dữ liệu lịch sử. Không gửi nhà in.")
    return f"Đã đọc tối đa {limit} đơn Shopify gần nhất và cập nhật Staging. " + out.getvalue().strip()


def refresh_pending():
    """Oldest unchecked/stale candidates first, at most five per request."""
    now = timezone.now()
    scope = list(ShopifyOrderStaging.objects.select_related("fulfillment_snapshot")
                 .order_by("-last_synced_at", "-pk")[:MAX_STAGING_ORDERS])
    candidates = [o for o in scope if classify_staging_order(
        o, getattr(o, "fulfillment_snapshot", None), now) in ("NO_SNAPSHOT", "STALE")
        and o.financial_status == "PAID"
        and o.fulfillment_status in ("UNFULFILLED", "NOT_FULFILLED")]
    candidates.sort(key=lambda o: (
        bool(getattr(o, "fulfillment_snapshot", None)),
        getattr(getattr(o, "fulfillment_snapshot", None), "checked_at", o.last_synced_at), o.pk))
    results = []
    for order in candidates[:BATCH_LIMIT]:
        try:
            info = read_and_save_snapshot(order)
        except ShopifyFulfillmentReadError as exc:
            results.append({"name": order.order_name, "error": str(exc)})
            # Stop on error to avoid hammering an unavailable or rate-limited API.
            break
        results.append({"name": order.order_name, "status": info["fulfillment_status"],
                        "fo": info["fulfillment_order_access"]})
    return results
