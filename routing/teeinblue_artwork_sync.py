"""Per-line customization reconciliation using the proven Seller order GET.

No supplier writes, no artwork downloads, no raw API response or personal
customization content stored. Match ONLY unique exact customization_id
within the independently verified order. SKU/quantity corroborate that match.
"""
import hashlib
import json
import re
from collections import Counter

from django.db import transaction

from shopify_staging.models import ShopifyOrderStaging
from .models import TeeinblueArtworkSnapshot, TeeinblueOrderReconciliation
from .teeinblue_reconciliation import (
    _assert_matches_shopify, _digits, _unwrap, normalize_order,
    save_verified_evidence, TeeinblueReconcileError,
)
from .teeinblue_seller import fetch_order_detail


def _hash(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, ensure_ascii=True, separators=(",", ":")
    ).encode()).hexdigest()


def _identifier(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    text = str(value).strip()
    return text if re.fullmatch(r"[A-Za-z0-9_-]{1,150}", text) else ""


def _qty(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,9}", text):
        return None
    n = int(text)
    return n if n > 0 else None


def _local_fingerprint(lines):
    # Hash all local facts used in the report; never save raw file URLs in this table.
    return _hash([{
        "pk": x.pk, "gid": x.shopify_line_gid, "customization_id": x.customization_id,
        "sku": x.fulfilled_sku, "shopify_sku": x.shopify_sku,
        "quantity": x.quantity, "variant": x.variant_title,
        "design": x.design_url, "preview": x.customization_image_url,
    } for x in lines])


def _ref_state(line):
    # Import lazily to avoid a circular import with the Artwork & Routing report.
    from .artwork_routing_review import inspect_artwork_reference
    return inspect_artwork_reference(line)["status"]


def compare_lines(lines, payload):
    """Return safe evidence, including unknown/ambiguous cases, for every local line."""
    p = _unwrap(payload)
    remote = p.get("line_items")
    if not isinstance(remote, list) or not all(isinstance(x, dict) for x in remote):
        raise TeeinblueReconcileError("Seller API chưa trả danh sách line_items hợp lệ.")
    if len(remote) > 500 or len(lines) > 500:
        raise TeeinblueReconcileError("Quá 500 dòng; cần đối chiếu riêng để tránh cắt mất dữ liệu.")
    local_counts = Counter(_identifier(x.customization_id) for x in lines)
    remote_ids = [_identifier(x.get("customization_id")) for x in remote]
    remote_counts = Counter(remote_ids)
    remote_line_ids = [_digits(x.get("id")) for x in remote]
    remote_line_counts = Counter(remote_line_ids)
    by_cid = {cid: i for i, cid in enumerate(remote_ids) if cid and remote_counts[cid] == 1}
    matched = set()
    rows = []
    for line in lines:
        cid = _identifier(line.customization_id)
        row = {
            "line_pk": line.pk, "customization_id": cid,
            "remote_line_id": "", "match": "MISSING_ID",
            "local_sku": _identifier(line.fulfilled_sku),
            "local_shopify_sku": _identifier(line.shopify_sku),
            "local_quantity": line.quantity, "remote_sku": "",
            "sku_status": "NOT_CHECKED", "quantity_status": "NOT_CHECKED",
            "variant_status": "NOT_CHECKED", "remote_quantity": None,
            "shopify_artwork": _ref_state(line),
            "seller_design_reference_present": False,
            "seller_reference_digest": "",
            "seller_customization_structure": False,
            "seller_design_structure": False,
        }
        if cid:
            if local_counts[cid] > 1 or remote_counts[cid] > 1:
                row["match"] = "AMBIGUOUS"
            elif cid not in by_cid:
                row["match"] = "NOT_FOUND"
            else:
                i = by_cid[cid]
                remote_id = remote_line_ids[i]
                if not remote_id or remote_line_counts[remote_id] != 1:
                    row["match"] = "AMBIGUOUS"
                else:
                    item = remote[i]
                    matched.add(i)
                    row["match"] = "MATCHED_CUSTOMIZATION"
                    row["remote_line_id"] = remote_id
                    sku = _identifier(item.get("sku"))
                    row["remote_sku"] = sku
                    fulfilled = _identifier(line.fulfilled_sku)
                    shopify = _identifier(line.shopify_sku)
                    row["sku_status"] = (
                        "NOT_RETURNED" if not sku else
                        "FULFILLED_SKU_MATCH" if fulfilled and sku == fulfilled else
                        "SHOPIFY_SKU_MATCH_ONLY" if shopify and sku == shopify else
                        "MISMATCH" if fulfilled or shopify else "MISSING_LOCAL"
                    )
                    q = _qty(item.get("quantity"))
                    row["remote_quantity"] = q
                    row["quantity_status"] = (
                        "NOT_RETURNED" if q is None else
                        "MATCH" if q == line.quantity else "MISMATCH"
                    )
                    # Only compare an explicitly returned title; never infer
                    # a variant from a catalog id, SKU or generic product name.
                    title = item.get("variant_title")
                    row["variant_status"] = (
                        "NOT_RETURNED" if not isinstance(title, str) or not title.strip() else
                        "MISSING_LOCAL" if not line.variant_title.strip() else
                        "MATCH" if title.strip() == line.variant_title.strip() else "MISMATCH"
                    )
                    # Presence flags only; do not treat arbitrary customization
                    # images or nested URLs as production-ready artwork.
                    refs = {
                        k: item[k].strip() for k in ("design_url", "artwork_url")
                        if isinstance(item.get(k), str) and item[k].strip()
                    }
                    row["seller_design_reference_present"] = bool(refs)
                    # Detect changed explicit references without retaining URL
                    # values. This is NOT a hash of the rendered file bytes.
                    row["seller_reference_digest"] = _hash(refs) if refs else ""
                    row["seller_customization_structure"] = any(
                        isinstance(item.get(k), (dict, list)) and bool(item[k])
                        for k in ("customization", "customizations")
                    )
                    row["seller_design_structure"] = bool(
                        isinstance(item.get("designs"), (list, dict)) and item["designs"]
                    )
        rows.append(row)
    return {
        "rows": rows, "remote_count": len(remote),
        "unmatched_remote_count": len(remote) - len(matched),
        # Fresh response diagnostics only: never persisted, never a line match.
        "unmatched_remote_lines": [
            {
                "line_id": remote_line_ids[i],
                "customization_id": remote_ids[i],
                "customization_type": (
                    "integer" if type(item.get("customization_id")) is int else
                    "string" if isinstance(item.get("customization_id"), str) else
                    "missing" if item.get("customization_id") is None else "other"
                ),
                "sku": _identifier(item.get("sku")),
                "quantity": _qty(item.get("quantity")),
            }
            for i, item in enumerate(remote) if i not in matched
        ],
        "local_fingerprint": _local_fingerprint(lines),
    }


def stored_artwork_report(order):
    """Local snapshot only. GET page never calls the network."""
    snapshot = TeeinblueArtworkSnapshot.objects.filter(order=order).first()
    if not snapshot:
        return None
    lines = list(order.lines.order_by("pk"))
    evidence = TeeinblueOrderReconciliation.objects.filter(order=order).first()
    stale = (
        snapshot.local_fingerprint != _local_fingerprint(lines)
        or evidence is None
        or snapshot.teeinblue_order_id != evidence.teeinblue_order_id
        or snapshot.source_fingerprint != evidence.evidence_fingerprint
    )
    return {
        "snapshot": snapshot, "stale": stale,
        "rows": snapshot.rows, "remote_count": snapshot.remote_count,
        "unmatched_remote_count": snapshot.unmatched_remote_count,
    }


def sync_artwork(*, order, actor, shop_name="", persist=False):
    """One explicit GET. Prefer saved Teeinblue ID, otherwise Shopify numeric ID."""
    if not getattr(actor, "is_authenticated", False) or not actor.is_active or not actor.is_staff:
        raise TeeinblueReconcileError("Chỉ nhân viên được đồng bộ thiết kế.")
    gid = re.fullmatch(r"gid://shopify/Order/([0-9]{1,20})", order.shopify_order_gid)
    if not gid:
        raise TeeinblueReconcileError("Shopify Order GID không hợp lệ.")
    stored = TeeinblueOrderReconciliation.objects.filter(order=order).first()
    lookup = stored.teeinblue_order_id if stored else gid.group(1)
    payload = fetch_order_detail(lookup, include_customization=True)
    normalized = normalize_order(payload)
    if lookup not in (normalized["teeinblue_order_id"], normalized["platform_order_id"]):
        raise TeeinblueReconcileError("ID Teeinblue trả về không khớp ID truy vấn.")
    _assert_matches_shopify(normalized, order, shop_name)
    if stored and stored.teeinblue_order_id != normalized["teeinblue_order_id"]:
        raise TeeinblueReconcileError("ID Teeinblue thay đổi so với liên kết đã lưu.")
    if not persist:
        result = compare_lines(list(order.lines.order_by("pk")), payload)
        return {**result, "teeinblue_order_id": normalized["teeinblue_order_id"], "saved": False}
    # Network is deliberately outside the transaction. Recheck identities and
    # local line data under the same transaction as the local evidence write.
    with transaction.atomic():
        locked = ShopifyOrderStaging.objects.select_for_update().get(pk=order.pk)
        _assert_matches_shopify(normalized, locked, shop_name)
        lines = list(locked.lines.select_for_update().order_by("pk"))
        result = compare_lines(lines, payload)
        evidence, _ = save_verified_evidence(
            order_id=locked.pk, normalized=normalized, actor=actor, shop_name=shop_name
        )
        TeeinblueArtworkSnapshot.objects.update_or_create(
            order=locked, defaults={
                "teeinblue_order_id": evidence.teeinblue_order_id,
                "source_fingerprint": evidence.evidence_fingerprint,
                "local_fingerprint": result["local_fingerprint"],
                "rows": result["rows"], "remote_count": result["remote_count"],
                "unmatched_remote_count": result["unmatched_remote_count"],
                "checked_by": actor,
            },
        )
    return {**result, "teeinblue_order_id": normalized["teeinblue_order_id"], "saved": True}
