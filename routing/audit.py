"""Batch read-only QA of Shopify staging: no external API calls or orders."""
import csv
from collections import Counter
from datetime import timedelta
from django.utils import timezone
from shopify_staging.models import ShopifyOrderStaging
from .shopify_mapping_preview import preview_staged_order

LABELS = {
    "FULFILLED": "Snapshot xác nhận Fulfilled/tracking - không chuyển",
    "FULFILLED_STAGING": "Staging báo đã Fulfilled - chưa đối soát snapshot, không chuyển",
    "NO_SNAPSHOT": "Chưa có snapshot",
    "STALE": "Snapshot quá 30 phút",
    "PAYMENT": "Thanh toán chưa xác nhận",
    "STATUS": "Shopify không ở trạng thái phù hợp",
    "FO_INCOMPLETE": "Chưa đọc hết Fulfillment Orders",
    "FO_UNAVAILABLE": "Chưa đọc được Fulfillment Orders - đối chiếu nguồn",
    "STAFF_REVIEW": "Cần xác minh thủ công tại nhà in gốc",
}


def classify_staging_order(order, snap, now=None):
    """Single shared fail-closed Shopify risk classification.

    Status describes the available EVIDENCE, never readiness to dispatch.
    Snapshot and staging are independent sources. Positive fulfillment
    evidence takes precedence over missing, stale or conflicting snapshots.
    """
    now = now or timezone.now()
    if snap and (
        snap.fulfillment_count or snap.tracking_count
        or snap.fulfillment_status in ("FULFILLED", "PARTIALLY_FULFILLED")
    ):
        return "FULFILLED"
    if order.fulfillment_status in ("FULFILLED", "PARTIALLY_FULFILLED"):
        return "FULFILLED_STAGING"
    if snap is None:
        return "NO_SNAPSHOT"
    if snap.checked_at < now - timedelta(minutes=30):
        return "STALE"
    if snap.financial_status != "PAID":
        return "PAYMENT"
    if snap.fulfillment_status not in ("UNFULFILLED", "NOT_FULFILLED"):
        return "STATUS"
    if snap.fulfillment_order_access == "PAGINATION_INCOMPLETE":
        return "FO_INCOMPLETE"
    if snap.fulfillment_order_access != "ACCESSIBLE_PARTIAL_SCOPE":
        return "FO_UNAVAILABLE"
    return "STAFF_REVIEW"

def build_batch_audit(limit=100):
    if not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    now = timezone.now()
    orders = []
    counts = Counter()
    for order in ShopifyOrderStaging.objects.order_by("-last_synced_at", "-pk")[:limit]:
        preview = preview_staged_order(order)
        snap = preview["snapshot"]
        state = classify_staging_order(order, snap, now)
        counts[state] += 1
        lines = []
        for entry in preview["lines"]:
            chosen = next((
                opt for opt in entry["provider_options"]
                if opt["code"] == entry["target"]
            ), None)
            lines.append({
                "sku": entry["line"].fulfilled_sku,
                "variant": entry["line"].variant_title,
                "source": entry["manual"].source_state if entry["manual"] else "",
                "target": entry["target"],
                "mapping_status": chosen["label"] if chosen else "Chưa chọn nhà in",
                "options": entry["provider_options"],
                "issues": entry["issues"],
            })
        orders.append({
            "pk": order.pk,
            "name": order.order_name,
            "state": state,
            "label": LABELS[state],
            "payment": snap.financial_status if snap else order.financial_status,
            "fulfillment": snap.fulfillment_status if snap else order.fulfillment_status,
            "staging_fulfillment": order.fulfillment_status,
            "snapshot_fulfillment": snap.fulfillment_status if snap else "",
            "fo_access": snap.fulfillment_order_access if snap else "NO_SNAPSHOT",
            "checked_at": snap.checked_at if snap else None,
            "lines": lines,
            "line_count": len(lines),
        })
    return {
        "orders": orders, "count": len(orders),
        "line_count": sum(o["line_count"] for o in orders),
        "limit": limit,
        "counts": [{"code": key, "label": LABELS[key], "count": counts[key]}
                   for key in LABELS if counts[key]],
        "can_send": False,
    }


def safe_csv_cell(value):
    text = str(value if value is not None else "").replace("\r", " ").replace("\n", " ")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def write_batch_csv(audit, stream):
    """Only operational metadata; no PII, design URL or tracking number."""
    writer = csv.writer(stream)
    writer.writerow(["order", "audit_state", "payment", "shopify_fulfillment",
                     "staging_fulfillment", "snapshot_fulfillment",
                     "fulfillment_order_access", "snapshot_at", "sku", "variant",
                     "source_state", "target_provider", "mapping_status", "warnings"])
    for order in audit["orders"]:
        for line in order["lines"] or [{}]:
            values = [
                order["name"], order["state"], order["payment"], order["fulfillment"],
                order["staging_fulfillment"], order["snapshot_fulfillment"],
                order["fo_access"], order["checked_at"] or "", line.get("sku", ""),
                line.get("variant", ""), line.get("source", ""), line.get("target", ""),
                line.get("mapping_status", ""), " | ".join(line.get("issues", [])),
            ]
            writer.writerow([safe_csv_cell(v) for v in values])
