"""Minimal, PII-free Teeinblue Seller order → Shopify Staging reconciliation.

Only Seller API GET data, no production order create/cancel, no Shopify writes.
No raw payload, artwork URL, customer/contact/shipping data is persisted.
Do NOT infer Teeinblue Product Base assigned print provider from SKU, mappings,
fulfillment status, producer IDs or unspecified API fields.
"""
import hashlib
import json
import re

from django.db import transaction

from shopify_staging.models import ShopifyOrderStaging
from .models import TeeinblueOrderReconciliation, TeeinblueReconciliationEvent
from .teeinblue_seller import fetch_order_detail, TeeinblueReadError


class TeeinblueReconcileError(ValueError):
    pass


ORDER_SAFE = ("id", "order_name", "platform_order_id", "platform_domain",
              "financial_status", "fulfillment_status", "status", "line_items")
ITEM_SAFE = ("id", "sku", "variant_id", "quantity", "customization_id",
             "design_url", "designs", "customizations", "artwork_url")


def _digits(value):
    if isinstance(value, bool):
        return ""
    s = str(value).strip()
    return s if re.fullmatch(r"\d{1,20}", s) else ""


def _safe_status(value):
    return value.strip()[:40] if isinstance(value, str) and re.fullmatch(
        r"[a-zA-Z0-9_ -]{1,40}", value.strip()
    ) else ""


def _unwrap(payload):
    if not isinstance(payload, dict):
        raise TeeinblueReconcileError("Teeinblue GET detail không trả object.")
    # Some APIs use a {data:{...}} envelope. Reject ambiguous wrappers.
    if isinstance(payload.get("data"), dict) and "id" not in payload:
        return payload["data"]
    return payload


def normalize_order(payload):
    """Parse only documented/safe fields; never infer origin provider."""
    p = _unwrap(payload)
    internal_id = _digits(p.get("id"))
    platform_id = _digits(p.get("platform_order_id"))
    name = p.get("order_name")
    if not internal_id or not platform_id:
        raise TeeinblueReconcileError(
            "Thiếu ID đơn nội bộ hoặc platform_order_id dạng số; không tự ghép đơn."
        )
    if not isinstance(name, str) or not re.fullmatch(r"#[a-zA-Z0-9_-]{1,60}", name):
        raise TeeinblueReconcileError("Thiếu mã hiển thị đơn an toàn (order_name).")
    raw_domain = p.get("platform_domain")
    domain = (
        raw_domain.strip().lower()[:180] if isinstance(raw_domain, str)
        and re.fullmatch(r"[a-zA-Z0-9.-]{4,180}", raw_domain.strip()) else ""
    )
    items = p.get("line_items")
    if not isinstance(items, list):
        items = None
    keys = sorted(k for k in ORDER_SAFE if k in p)
    item_keys = sorted({
        k for item in items if isinstance(item, dict) for k in ITEM_SAFE if k in item
    }) if items is not None else []
    # Presence flags show only schema shape; never store file path or content.
    design_present = bool(
        items is not None and any(
            isinstance(item, dict)
            and any(item.get(k) for k in ("design_url", "designs", "artwork_url", "customizations"))
            for item in items
        )
    )
    normalized = {
        "teeinblue_order_id": internal_id,
        "platform_order_id": platform_id,
        "teeinblue_order_name": name,
        "shop_domain": domain,
        "financial_status": _safe_status(p.get("financial_status")),
        "fulfillment_status": _safe_status(p.get("fulfillment_status")),
        "teeinblue_status": _safe_status(p.get("status")),
        "item_count": len(items) if items is not None else None,
        "known_order_fields": keys,
        "known_item_fields": item_keys,
        "design_structure_present": design_present,
        # Not a supported/order-documented Seller API field.
        "provider_assignment_verified": False,
    }
    blob = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    normalized["evidence_fingerprint"] = hashlib.sha256(blob.encode()).hexdigest()
    return normalized


def _assert_matches_shopify(normalized, order, shop_name=""):
    gid = order.shopify_order_gid
    match = re.fullmatch(r"gid://shopify/Order/(\d+)", gid)
    if not match:
        raise TeeinblueReconcileError(
            "Shopify Staging Order GID chưa đúng định dạng; không ghép bằng tên."
        )
    if match.group(1) != normalized["platform_order_id"]:
        raise TeeinblueReconcileError(
            "platform_order_id Teeinblue không khớp Shopify GID. Không lưu dữ liệu."
        )
    if order.order_name.lstrip("#").casefold() != normalized["teeinblue_order_name"].lstrip("#").casefold():
        raise TeeinblueReconcileError(
            "Mã đơn hiển thị Teeinblue không khớp Shopify. Cần nhân viên đối chiếu."
        )
    # Check exact domain only if both sides provide one; no loose matching.
    if normalized["shop_domain"] and shop_name:
        if normalized["shop_domain"] != shop_name.strip().lower():
            raise TeeinblueReconcileError(
                "Đơn thuộc shop khác Shopify đang cấu hình. Không lưu."
            )


@transaction.atomic
def save_verified_evidence(*, order_id, normalized, actor, shop_name=""):
    if not getattr(actor, "is_authenticated", False) or not actor.is_active or not actor.is_staff:
        raise TeeinblueReconcileError("Chỉ tài khoản nhân viên mới được lưu bằng chứng.")
    order = ShopifyOrderStaging.objects.select_for_update().get(pk=order_id)
    _assert_matches_shopify(normalized, order, shop_name)
    existing = TeeinblueOrderReconciliation.objects.select_for_update().filter(order=order).first()
    if existing and existing.teeinblue_order_id != normalized["teeinblue_order_id"]:
        raise TeeinblueReconcileError(
            "Một đơn Shopify đã liên kết ID Teeinblue khác. Cần đối soát thủ công."
        )
    if TeeinblueOrderReconciliation.objects.filter(
        teeinblue_order_id=normalized["teeinblue_order_id"]
    ).exclude(order=order).exists():
        raise TeeinblueReconcileError(
            "ID Teeinblue đã liên kết với đơn Shopify khác."
        )
    if existing and existing.evidence_fingerprint == normalized["evidence_fingerprint"]:
        return existing, False
    prev = existing.evidence_fingerprint if existing else ""
    if existing:
        for name, val in normalized.items():
            setattr(existing, name, val)
        existing.checked_by = actor
        existing.save()
        rec = existing
        kind = "READ_EVIDENCE_UPDATED"
    else:
        rec = TeeinblueOrderReconciliation.objects.create(
            order=order, checked_by=actor, **normalized
        )
        kind = "READ_EVIDENCE_CREATED"
    TeeinblueReconciliationEvent.objects.create(
        evidence=rec, actor=actor, event_type=kind,
        previous_fingerprint=prev,
        current_fingerprint=rec.evidence_fingerprint,
    )
    return rec, True


def preview_teeinblue_order(*, order, teeinblue_id, persist=False, actor=None, shop_name=""):
    """One opt-in GET by numeric ID; persist sanitized evidence only if requested."""
    payload = fetch_order_detail(teeinblue_id, include_customization=True)
    normalized = normalize_order(payload)
    # The detail endpoint may accept Teeinblue ID or Shopify platform ID.
    # It must return one of those exact identifiers; never save unrelated data.
    requested = str(teeinblue_id).strip()
    if requested not in (normalized["teeinblue_order_id"], normalized["platform_order_id"]):
        raise TeeinblueReconcileError(
            "API trả về đơn có ID không khớp với ID vừa truy vấn. Không lưu."
        )
    _assert_matches_shopify(normalized, order, shop_name)
    if persist:
        evidence, changed = save_verified_evidence(
            order_id=order.pk, normalized=normalized, actor=actor, shop_name=shop_name
        )
    else:
        evidence, changed = None, False
    return {"summary": normalized, "saved": bool(evidence), "changed": changed}
