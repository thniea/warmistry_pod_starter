"""Dreamship GET item evidence only, no order creation or mapping mutation."""
import os
import re
from .provider_api import ProviderProbeError, _get_json


def inspect_dreamship_item(mapping):
    token = os.getenv("DREAMSHIP_API_KEY", "").strip()
    if not token:
        raise ProviderProbeError("Thiếu DREAMSHIP_API_KEY trong .env.")
    item_id = str(mapping.catalog_item_id or "").strip()
    variant_id = str(mapping.variant_id or "").strip()
    if not re.fullmatch(r"[1-9][0-9]{0,17}", item_id):
        raise ProviderProbeError("Dreamship item ID phải là số nguyên dương từ catalog.")
    raw = _get_json(
        f"https://api.dreamship.com/v1/items/{item_id}/",
        {"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    if not isinstance(raw, dict) or str(raw.get("id")) != item_id:
        raise ProviderProbeError("Dreamship không trả đúng item ID; không xác minh mapping.")
    # Response shape may differ by merchant/API revision. Only expose documented
    # print-area keys and exact variant ID evidence if explicitly present.
    variants = raw.get("item_variants", raw.get("variants"))
    if not isinstance(variants, list):
        variants = []
    variant_matches = [v for v in variants if isinstance(v, dict)
                       and str(v.get("id")) == variant_id]
    variant_found = bool(variant_id and len(variant_matches) == 1)
    areas = raw.get("print_areas")
    if not isinstance(areas, list):
        areas = []
    keys = []
    for area in areas[:50]:
        if isinstance(area, dict):
            key = area.get("key")
            if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", key):
                keys.append(key)
    area_found = bool(mapping.print_area_key and keys.count(mapping.print_area_key.strip()) == 1)
    return {
        "provider": "DREAMSHIP", "status": "ITEM_FOUND_READ_ONLY",
        "item_id": item_id, "variant": variant_id,
        "variant_id_found": variant_found, "mapping_area_found": area_found,
        "print_areas": keys, "area": None, "areas": [],
        "can_send": False,
        "note": "Chỉ xác minh item; variant và vùng in cần bằng chứng riêng. Không quy đổi đơn vị kích thước.",
    }
