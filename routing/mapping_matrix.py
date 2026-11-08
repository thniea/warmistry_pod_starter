"""Reusable read-only SKU+variant mapping matrix across Shopify staging orders.

A mapping is a reusable operator-reviewed product configuration. It is NOT
proof of print-file compatibility, cancellation at the original provider,
remote order creation, or approval to dispatch.
"""
from collections import defaultdict

from shopify_staging.models import ShopifyLineStaging

from .models import ProviderProductMapping

PROVIDER_CODES = ("PRINTIFY", "DREAMSHIP", "PRINTWAY")


def _mapping_status(mapping, provider_code):
    if mapping is None:
        return "MISSING", "Chưa cấu hình", False
    if not mapping.is_active:
        return "INACTIVE", "Không hoạt động", False
    if not mapping.provider.active:
        return "PROVIDER_INACTIVE", "Nhà in tạm ngừng", False
    if not mapping.is_verified:
        return "REVIEW", "Chờ xác minh", False
    if not all((mapping.catalog_item_id, mapping.variant_id, mapping.print_area_key)):
        return "INCOMPLETE", "Thiếu mã/vùng in", False
    if provider_code == "PRINTIFY":
        ident = mapping.print_provider_id.strip()
        if not ident.isdecimal() or int(ident) <= 0:
            return "INCOMPLETE", "Thiếu Print Provider ID", False
    return "VERIFIED_RECORD", "Đã đánh dấu xác minh", True


def build_mapping_matrix(max_lines=500):
    """Deduplicate by exact physical SKU+variant; never guess from collections."""
    if not 1 <= max_lines <= 1000:
        raise ValueError("max_lines must be between 1 and 1000")
    query = (
        ShopifyLineStaging.objects
        .select_related("order")
        .order_by("-last_synced_at", "-pk")[:max_lines]
    )
    grouped = {}
    for line in query:
        key = ((line.fulfilled_sku or "").strip(), (line.variant_title or "").strip())
        if key not in grouped:
            grouped[key] = {
                "sku": key[0], "variant": key[1],
                "line_count": 0, "quantity": 0,
                "order_ids": set(), "example_order": line.order,
                "example_product": line.product_title,
            }
        row = grouped[key]
        row["line_count"] += 1
        row["quantity"] += line.quantity
        row["order_ids"].add(line.order_id)

    skus = {key[0] for key in grouped if key[0]}
    mappings = ProviderProductMapping.objects.filter(
        source_sku__in=skus,
    ).select_related("provider")
    by_key = {}
    for mapping in mappings:
        by_key[(
            mapping.source_sku.strip(),
            mapping.source_variant.strip(),
            mapping.provider.code,
        )] = mapping

    rows = []
    for (sku, variant), data in grouped.items():
        providers = []
        for provider_code in PROVIDER_CODES:
            mapping = by_key.get((sku, variant, provider_code))
            status, label, reviewed = _mapping_status(mapping, provider_code)
            if not sku or not variant:
                status, label, reviewed = "MISSING_SOURCE", "Thiếu SKU/biến thể", False
            providers.append({
                "code": provider_code,
                "mapping": mapping,
                "status": status,
                "label": label,
                "reviewed": reviewed,
            })
        rows.append({
            "sku": sku,
            "variant": variant,
            "example_product": data["example_product"],
            "example_order": data["example_order"],
            "line_count": data["line_count"],
            "order_count": len(data["order_ids"]),
            "quantity": data["quantity"],
            "providers": providers,
        })
    return {
        "rows": rows,
        "distinct_combinations": len(rows),
        "inspected_lines": sum(row["line_count"] for row in rows),
        "limit": max_lines,
        "can_send": False,
    }
