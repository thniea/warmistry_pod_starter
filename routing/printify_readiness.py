"""Printify Blueprint / provider / variant verification and US shipping check.

All requests are official Printify v1 Catalog GET. Shipping rates are in cents.
This is a candidate review only: no production order, no contact data, no writes.
"""
from routing.printify_catalog import (
    BASE, _headers, _positive_id, _safe, inspect_blueprint,
)
from routing.provider_api import _get_json, ProviderProbeError


def _money_cents(value, currency):
    """Do not silently convert unverified / noninteger amounts."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return "unknown"
    if not isinstance(currency, str) or currency not in ("USD", "EUR", "GBP", "CAD"):
        return "unknown"
    return f"{value / 100:.2f} {currency}"


def inspect_printify_variant_readiness(blueprint_id, provider_id, variant_id):
    blueprint_id = _positive_id(blueprint_id, "Blueprint ID")
    provider_id = _positive_id(provider_id, "Print Provider ID")
    variant_id = _positive_id(variant_id, "Variant ID")

    # Reuse current catalog checks: verify this provider actually offers the
    # blueprint and the requested variant, fail closed otherwise.
    base = inspect_blueprint(blueprint_id, provider_id=provider_id)
    selected = [v for v in base["variants"] if v["id"] == str(variant_id)]
    if not selected:
        raise ProviderProbeError(
            "Variant ID không nằm trong 50 biến thể đầu đã đọc. "
            "Chưa thể xác nhận bằng công cụ này (không tự chọn biến thể khác)."
        )
    headers = _headers()
    size = _get_json(f"{BASE}/blueprints/{blueprint_id}/size_guide.json", headers)
    if not isinstance(size, dict):
        raise ProviderProbeError("Printify size guide không trả object hợp lệ.")
    guide_sizes = size.get("sizes") or []
    guide_types = size.get("types") or []
    if not isinstance(guide_sizes, list) or not isinstance(guide_types, list):
        raise ProviderProbeError("Printify size guide có cấu trúc không hợp lệ.")

    # Printify size guide: each type's ranges[i] belongs to sizes[i].
    # Show the actual numeric bounds and units, not only the labels
    # ("Heart, Round" and "Width, Height") that conceal physical dimensions.
    dimensions = []
    for guide_type in guide_types[:20]:
        if not isinstance(guide_type, dict):
            continue
        ranges = guide_type.get("ranges") or []
        if not isinstance(ranges, list):
            continue
        measure = _safe(guide_type.get("name"), 60)
        unit = _safe(guide_type.get("units"), 24)
        for index, size_label in enumerate(guide_sizes[:30]):
            value = ranges[index] if index < len(ranges) else None
            if not isinstance(value, dict):
                continue
            low = _safe(value.get("from"), 30)
            high = _safe(value.get("to"), 30)
            if not low and not high:
                continue
            display = low if low == high or not high else (
                high if not low else f"{low}–{high}"
            )
            dimensions.append({
                "size": _safe(size_label, 70),
                "measure": measure,
                "unit": unit,
                "value": display,
            })

    raw = _get_json(
        f"{BASE}/blueprints/{blueprint_id}/print_providers/{provider_id}/shipping.json",
        headers,
    )
    if not isinstance(raw, dict) or not isinstance(raw.get("profiles"), list):
        raise ProviderProbeError(
            "Printify Shipping API không có profiles; cần kiểm tra schema trước."
        )
    matched_us = []
    matching_profiles = 0
    for profile in raw["profiles"]:
        if not isinstance(profile, dict):
            continue
        ids = profile.get("variant_ids") or []
        if not isinstance(ids, list):
            continue
        if variant_id not in ids:
            continue
        matching_profiles += 1
        countries = profile.get("countries") or []
        if not isinstance(countries, list) or "US" not in countries:
            continue
        first = profile.get("first_item") or {}
        additional = profile.get("additional_items") or {}
        if not isinstance(first, dict) or not isinstance(additional, dict):
            continue
        matched_us.append({
            "first_item": _money_cents(first.get("cost"), first.get("currency")),
            "additional_item": _money_cents(
                additional.get("cost"), additional.get("currency")
            ),
        })
    handling = raw.get("handling_time") or {}
    if not isinstance(handling, dict):
        handling = {}
    return {
        "blueprint_id": blueprint_id,
        "blueprint_title": base["title"],
        "provider_id": provider_id,
        "provider_title": next(
            (p["title"] for p in base["providers"] if p["id"] == provider_id),
            "unknown",
        ),
        "variant_id": variant_id,
        "variant_title": selected[0]["title"],
        "size_guide_sizes": [_safe(x, 70) for x in guide_sizes[:30]],
        "size_guide_types": [
            _safe(x.get("name"), 70)
            for x in guide_types[:20] if isinstance(x, dict)
        ],
        "size_guide_has_values": bool(guide_sizes or guide_types),
        "size_guide_measurements": dimensions,
        "matching_shipping_profiles": matching_profiles,
        "us_shipping_profiles": matched_us[:15],
        "us_shipping_listed": bool(matched_us),
        "handling_time": _safe(handling.get("value"), 30),
        "handling_unit": _safe(handling.get("unit"), 30),
        "verified_for_production": False,
        "can_dispatch": False,
    }
