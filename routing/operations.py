"""Staff operations work queue for recent locally synced Shopify staging.

Everything is read-only. The first 500 newest staging orders are a bounded
sample (not the entire Shopify shop). No live dispatch decision is ever made.
Search/filter and CSV operate only on that same, explicitly labelled sample.
"""
import csv
from collections import Counter

from django.core.paginator import Paginator
from django.utils import timezone

from pod.models import CustomerOrder
from shopify_staging.models import ShopifyOrderStaging
from .audit import LABELS, classify_staging_order, safe_csv_cell
from .mapping_matrix import PROVIDER_CODES, _mapping_status
from .models import ProviderManualVerification, ProviderProductMapping
from .services import safe_for_demo

MAX_STAGING_ORDERS = 500
PAGE_SIZE = 25
VALID_STATES = ("ALL",) + tuple(LABELS)
PRIORITY_CODES = {"FULFILLED", "FULFILLED_STAGING"}
CHECK_ACTIONS = {
    "FULFILLED": "Giữ nguyên; không chuyển xưởng",
    "FULFILLED_STAGING": "Giữ nguyên; đối chiếu snapshot",
    "NO_SNAPSHOT": "Cần lấy snapshot Shopify",
    "STALE": "Cần làm mới snapshot",
    "PAYMENT": "Đối soát thanh toán",
    "STATUS": "Đối soát trạng thái đơn",
    "FO_INCOMPLETE": "Kiểm tra dữ liệu Fulfillment Orders",
    "FO_UNAVAILABLE": "Kiểm tra quyền và Fulfillment Orders",
    "STAFF_REVIEW": "Đối soát nhà in gốc",
}


def _requested_filters(params):
    query = str(params.get("q", "") or "").strip()[:80]
    state = str(params.get("state", "ALL") or "ALL").upper().strip()
    if state not in VALID_STATES:
        state = "ALL"
    return query, state


def _safe_snapshot(order):
    return getattr(order, "fulfillment_snapshot", None)


def build_operations_dashboard(params=None):
    """Return a bounded, paginated queue; never fetch remote Shopify/provider data."""
    params = params or {}
    query, selected_state = _requested_filters(params)
    now = timezone.now()
    source = list(
        ShopifyOrderStaging.objects
        .select_related("fulfillment_snapshot")
        .prefetch_related("lines")
        .order_by("-last_synced_at", "-pk")[:MAX_STAGING_ORDERS]
    )
    all_states = Counter()
    indexed = []
    needle = query.casefold()
    for order in source:
        snapshot = _safe_snapshot(order)
        state = classify_staging_order(order, snapshot, now)
        all_states[state] += 1
        if needle:
            labels = [order.order_name]
            for line in order.lines.all():
                labels.extend([line.fulfilled_sku, line.shopify_sku, line.variant_title])
            if not any(needle in (text or "").casefold() for text in labels):
                continue
        if selected_state != "ALL" and state != selected_state:
            continue
        indexed.append((order, snapshot, state))

    paginator = Paginator(indexed, PAGE_SIZE)
    page = paginator.get_page(params.get("page", 1))
    selected = list(page.object_list)
    lines_by_order = {
        order.pk: list(order.lines.all()) for order, _, _ in selected
    }
    all_lines = [line for lines in lines_by_order.values() for line in lines]
    line_ids = [line.pk for line in all_lines]
    latest_verifications = {}
    if line_ids:
        for verification in (
            ProviderManualVerification.objects
            .filter(line_id__in=line_ids)
            .order_by("line_id", "-verified_at", "-pk")
        ):
            latest_verifications.setdefault(verification.line_id, verification)

    skus = {line.fulfilled_sku.strip() for line in all_lines if line.fulfilled_sku.strip()}
    variants = {line.variant_title.strip() for line in all_lines if line.variant_title.strip()}
    mappings = {}
    if skus and variants:
        for mapping in (
            ProviderProductMapping.objects
            .filter(source_sku__in=skus, source_variant__in=variants,
                    provider__code__in=PROVIDER_CODES)
            .select_related("provider")
        ):
            mappings[(mapping.source_sku, mapping.source_variant, mapping.provider.code)] = mapping

    rows = []
    for order, snapshot, state in selected:
        lines = lines_by_order[order.pk]
        valid_mapping_lines = 0
        mapped_lines = 0
        verified_source_lines = 0
        product_samples = []
        for line in lines:
            sku, variant = line.fulfilled_sku.strip(), line.variant_title.strip()
            if sku and sku not in product_samples:
                product_samples.append(sku)
            if sku and variant:
                options = [
                    _mapping_status(mappings.get((sku, variant, provider)), provider)
                    for provider in PROVIDER_CODES
                ]
                if any(opt[0] != "MISSING" for opt in options):
                    mapped_lines += 1
                if any(opt[2] for opt in options):
                    valid_mapping_lines += 1
            review = latest_verifications.get(line.pk)
            if review is not None:
                verified_source_lines += 1
        rows.append({
            "pk": order.pk, "name": order.order_name,
            "state": state, "state_label": LABELS[state],
            "status_kind": "locked" if state in PRIORITY_CODES else "review",
            "action": CHECK_ACTIONS[state],
            "payment": snapshot.financial_status if snapshot else order.financial_status,
            "staging_status": order.fulfillment_status,
            "snapshot_status": snapshot.fulfillment_status if snapshot else "",
            "fo_scope": snapshot.fulfillment_order_access if snapshot else "NO_SNAPSHOT",
            "snapshot_at": snapshot.checked_at if snapshot else None,
            "synced_at": order.last_synced_at,
            "sku_examples": product_samples[:3],
            "line_count": len(lines),
            "mapped_lines": mapped_lines,
            "locally_verified_mapping_lines": valid_mapping_lines,
            "staff_recorded_lines": verified_source_lines,
            "can_send": False,
        })
    demo = []
    demo_queryset = (
        CustomerOrder.objects.filter(order_number__startswith="DEMO-ROUTE-",
                                     shopify_order_gid__isnull=True,
                                     financial_status="SIMULATED_PAID")
        .prefetch_related("fulfillments", "items")
        .order_by("-created_at", "-pk")[:10]
    )
    for order in demo_queryset:
        if safe_for_demo(order):
            fulfillments = list(order.fulfillments.all())
            demo.append({
                "pk": order.pk, "number": order.order_number,
                "item_count": len(order.items.all()),
                "fulfillment_count": len(fulfillments),
                "status": ", ".join(f.production_status for f in fulfillments)
                if fulfillments else "CHƯA MÔ PHỎNG",
            })
    status_filters = [
        {"code": "ALL", "label": "Tất cả", "count": len(source)},
    ] + [
        {"code": code, "label": label, "count": all_states[code]}
        for code, label in LABELS.items()
    ]
    return {
        "rows": rows, "page": page, "state": selected_state, "q": query,
        "scope": len(source), "matching": len(indexed),
        "sample_limit": MAX_STAGING_ORDERS,
        "counts": status_filters,
        "blocked": sum(all_states[x] for x in PRIORITY_CODES),
        "missing_snapshot": all_states["NO_SNAPSHOT"],
        "stale_snapshot": all_states["STALE"],
        "reviewable": sum(all_states.values())
        - sum(all_states[x] for x in PRIORITY_CODES),
        "demo": demo,
        "send_enabled": False,
    }


def write_operations_csv(data, stream):
    """Export filtered operational-only data from bounded sample; no PII."""
    writer = csv.writer(stream)
    writer.writerow([
        "order", "audit_state", "payment", "shopify_staging_status",
        "shopify_snapshot_status", "fulfillment_orders_scope",
        "source_sku_summary", "line_count", "mapped_line_count",
        "locally_verified_mapping_lines", "staff_review_record_count",
        "next_review_step", "dispatch_allowed",
    ])
    for row in data["rows"]:
        values = [
            row["name"], row["state"], row["payment"],
            row["staging_status"], row["snapshot_status"], row["fo_scope"],
            " | ".join(row["sku_examples"]), row["line_count"],
            row["mapped_lines"], row["locally_verified_mapping_lines"],
            row["staff_recorded_lines"], row["action"], "NO",
        ]
        writer.writerow([safe_csv_cell(value) for value in values])
