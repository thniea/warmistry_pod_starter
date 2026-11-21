"""Shared explicit Shopify read and local-only snapshot write."""
from django.db import transaction
from .fulfillment_api import get_fulfillment_snapshot, ShopifyFulfillmentReadError
from .models import ShopifyOrderStaging, ShopifyFulfillmentSnapshot


def read_and_save_snapshot(order):
    info = get_fulfillment_snapshot(order.shopify_order_gid)
    return save_snapshot(order, info)


def save_snapshot(order, info):
    if info["name"] != order.order_name:
        raise ShopifyFulfillmentReadError("Mã đơn Shopify không trùng bản staging; không lưu.")
    with transaction.atomic():
        locked = ShopifyOrderStaging.objects.select_for_update().get(pk=order.pk)
        if locked.shopify_order_gid != order.shopify_order_gid or locked.order_name != info["name"]:
            raise ShopifyFulfillmentReadError("Định danh đơn đã đổi; không lưu.")
        previous = ShopifyFulfillmentSnapshot.objects.filter(order=locked).first()
        positive = lambda status: status in ("FULFILLED", "PARTIALLY_FULFILLED")
        old_signal = positive(locked.fulfillment_status) or bool(previous and (
            positive(previous.fulfillment_status) or previous.fulfillment_count or previous.tracking_count))
        new_signal = positive(info["fulfillment_status"]) or info["fulfillment_count"] or info["tracking_count"]
        if old_signal and not new_signal:
            raise ShopifyFulfillmentReadError(
                "Dữ liệu mới mâu thuẫn bằng chứng Fulfilled/tracking cũ; giữ khóa, cần đối soát thủ công.")
        ShopifyFulfillmentSnapshot.objects.update_or_create(order=locked, defaults={
            k: info[k] for k in ("financial_status", "fulfillment_status", "fulfillment_count",
                "tracking_count", "fulfillment_statuses", "fulfillment_order_access", "fulfillment_orders")
        })
        locked.financial_status = info["financial_status"]
        locked.fulfillment_status = info["fulfillment_status"]
        # A fulfillment-only read does not refresh line items or artwork metadata.
        # Keep the staging sync timestamp and the recent-order queue ordering intact.
        # ShopifyFulfillmentSnapshot.checked_at records the separate status check.
        locked.save(update_fields=["financial_status", "fulfillment_status"])
    return info
