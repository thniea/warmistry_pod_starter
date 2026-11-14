"""Seller API evidence discovery: field presence, never provider inference."""
import re
from .teeinblue_reconciliation import (
    _assert_matches_shopify, _unwrap, normalize_order, TeeinblueReconcileError,
)
from .teeinblue_seller import fetch_order_detail
from .models import TeeinblueOrderReconciliation

CANDIDATE_FIELDS = (
    "product_base_id", "product_base", "campaign_id", "product_id",
    "variant_id", "print_provider_id", "print_provider", "fulfillment_provider",
)


def summarize_fields(items):
    return {
        field: sum(item.get(field) not in (None, "", [], {}) for item in items)
        for field in CANDIDATE_FIELDS
    }


def inspect_payload(payload):
    data = _unwrap(payload)
    items = data.get("line_items")
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise TeeinblueReconcileError("Phản hồi thiếu danh sách dòng hàng hợp lệ.")
    if len(items) > 500:
        raise TeeinblueReconcileError("Quá 500 dòng; không cắt dữ liệu.")
    return {
        "line_count": len(items),
        "candidate_field_counts": summarize_fields(items),
        "rows": [
            {"index": index, "fields": [
                f for f in CANDIDATE_FIELDS
                if item.get(f) not in (None, "", [], {})
            ]}
            for index, item in enumerate(items, 1)
        ],
        "provider_assignment_verified": False,
    }


def inspect_staging_product_base(order, shop_name=""):
    match = re.fullmatch(r"gid://shopify/Order/([0-9]{1,20})", order.shopify_order_gid)
    if not match:
        raise TeeinblueReconcileError("Shopify Order GID không hợp lệ.")
    known = TeeinblueOrderReconciliation.objects.filter(order=order).first()
    lookup = known.teeinblue_order_id if known else match.group(1)
    payload = fetch_order_detail(lookup, include_customization=True)
    evidence = normalize_order(payload)
    if lookup not in (evidence["teeinblue_order_id"], evidence["platform_order_id"]):
        raise TeeinblueReconcileError("ID trả về không khớp ID truy vấn.")
    _assert_matches_shopify(evidence, order, shop_name)
    if known and known.teeinblue_order_id != evidence["teeinblue_order_id"]:
        raise TeeinblueReconcileError("ID Teeinblue thay đổi so với liên kết đã lưu.")
    return {**inspect_payload(payload), "teeinblue_order_id": evidence["teeinblue_order_id"]}
