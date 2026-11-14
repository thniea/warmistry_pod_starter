"""Verified Printify order readback: real provider status, never a create call.

A provider order is linked only when its documented metadata.shop_order_id
matches the Shopify numeric platform ID or this order's existing pilot
reference. A display name, SKU, or operator-entered label is not proof.
"""
import re
from django.db import IntegrityError, transaction
from shopify_staging.models import ShopifyOrderStaging
from .models import PrintifyOrderObservation, PilotDispatchIntent, PilotDispatchReservation
from .printify_catalog import _headers, _positive_id
from .provider_api import ProviderProbeError, _get_json

BASE = "https://api.printify.com/v1/shops"


def _safe_id(value, label):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ProviderProbeError(f"{label} không hợp lệ.")
    s = str(value).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", s):
        raise ProviderProbeError(f"{label} không hợp lệ.")
    return s


def _safe_text(value, pattern, fallback=""):
    if not isinstance(value, str):
        return fallback
    s = value.strip()
    return s if re.fullmatch(pattern, s) else fallback


def _expected_references(order):
    gid = re.fullmatch(r"gid://shopify/Order/([0-9]{1,20})", order.shopify_order_gid)
    if not gid:
        raise ProviderProbeError("Shopify Order GID không hợp lệ.")
    refs = {gid.group(1)}
    refs.update(PilotDispatchIntent.objects.filter(
        line__order=order
    ).values_list("reference", flat=True))
    refs.update(PilotDispatchReservation.objects.filter(
        line__order=order
    ).values_list("idempotency_key", flat=True))
    return refs


def parse_printify_order(payload, *, expected_id, expected_references):
    """Whitelist provider metadata; no address/email/URL or raw payload persisted."""
    if not isinstance(payload, dict) or str(payload.get("id") or "") != expected_id:
        raise ProviderProbeError("Printify trả ID đơn không khớp yêu cầu.")
    meta = payload.get("metadata")
    if not isinstance(meta, dict):
        raise ProviderProbeError("Printify chưa trả metadata liên kết đơn.")
    reference = _safe_id(meta.get("shop_order_id"), "Printify shop_order_id")
    if reference not in expected_references:
        raise ProviderProbeError(
            "Printify shop_order_id không khớp Shopify ID hoặc mã pilot của đơn này. "
            "Không lưu hoặc suy đoán theo tên/SKU."
        )
    state = _safe_text(payload.get("status"), r"[A-Za-z0-9_-]{1,48}")
    if not state:
        raise ProviderProbeError("Printify chưa trả trạng thái đơn hợp lệ.")
    items = payload.get("line_items")
    shipments = payload.get("shipments")
    if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
        raise ProviderProbeError("Printify chưa trả line_items hợp lệ.")
    if shipments is None:
        shipments = []
    if not isinstance(shipments, list) or not all(isinstance(x, dict) for x in shipments):
        raise ProviderProbeError("Printify chưa trả shipments hợp lệ.")
    if len(items) > 500 or len(shipments) > 500:
        raise ProviderProbeError("Đơn quá lớn; không cắt bớt dữ liệu đối soát.")
    # Operational tracking identifiers only. Never keep destination or tracking URL.
    safe_shipments = []
    for row in shipments:
        carrier = _safe_text(row.get("carrier"), r"[A-Za-z0-9 _.-]{1,60}", "UNKNOWN")
        number = _safe_text(row.get("number"), r"[A-Za-z0-9 -]{1,100}")
        safe_shipments.append({"carrier": carrier, "number": number})
    return {
        "matched_reference": reference, "provider_status": state,
        "item_count": len(items), "shipment_count": len(shipments),
        "tracking_count": sum(bool(x["number"]) for x in safe_shipments),
        "shipments": safe_shipments,
    }


def read_printify_order(*, order, shop_id, provider_order_id):
    shop_id = str(_positive_id(shop_id, "Printify Shop ID"))
    provider_order_id = _safe_id(provider_order_id, "Printify Order ID")
    data = _get_json(f"{BASE}/{shop_id}/orders/{provider_order_id}.json", _headers())
    summary = parse_printify_order(
        data, expected_id=provider_order_id,
        expected_references=_expected_references(order),
    )
    return {"shop_id": shop_id, "provider_order_id": provider_order_id, **summary}


@transaction.atomic
def save_observation(*, order, summary, actor):
    if not actor or not actor.is_authenticated or not actor.is_active or not actor.is_staff:
        raise ProviderProbeError("Chỉ nhân viên có quyền mới được lưu đối soát.")
    locked = ShopifyOrderStaging.objects.select_for_update().get(pk=order.pk)
    if summary["matched_reference"] not in _expected_references(locked):
        raise ProviderProbeError("Liên kết đơn đã thay đổi; không lưu.")
    key = {"shop_id": summary["shop_id"], "provider_order_id": summary["provider_order_id"]}
    existing = PrintifyOrderObservation.objects.select_for_update().filter(**key).first()
    if existing and existing.order_id != locked.pk:
        raise ProviderProbeError("Đơn Printify đã được liên kết với đơn Shopify khác.")
    defaults = {k: summary[k] for k in (
        "matched_reference", "provider_status", "item_count", "shipment_count",
        "tracking_count", "shipments",
    )}
    try:
        with transaction.atomic():
            obj, created = PrintifyOrderObservation.objects.select_for_update().get_or_create(
                **key, defaults={"order": locked, "checked_by": actor, **defaults}
            )
            if not created:
                if obj.order_id != locked.pk:
                    raise ProviderProbeError("Đơn Printify đã được liên kết với đơn Shopify khác.")
                for name, value in defaults.items():
                    setattr(obj, name, value)
                obj.checked_by = actor
                obj.save()
    except IntegrityError as exc:
        raise ProviderProbeError("Đối soát trùng đồng thời; tải lại trang.") from exc
    return obj


def observe_printify_order(*, order, shop_id, provider_order_id, actor, persist=False):
    """Explicit GET and optional local evidence write; no provider POST/DELETE."""
    if not actor or not actor.is_authenticated or not actor.is_active or not actor.is_staff:
        raise ProviderProbeError("Chỉ nhân viên có quyền mới được đối soát.")
    result = read_printify_order(order=order, shop_id=shop_id, provider_order_id=provider_order_id)
    if persist:
        save_observation(order=order, summary=result, actor=actor)
    return {**result, "saved": persist}
