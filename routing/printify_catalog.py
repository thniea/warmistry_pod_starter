"""No-PII, read-only Printify Catalog inspectors.

Source: official Printify v1 Catalog endpoints. Catalog blueprints are NOT
published shop products and do NOT prove variant/material/shipping equivalence.

No Shopify/Printify writes, no order API calls, no database persistence.
"""
import os
import re
from routing.provider_api import _get_json, ProviderProbeError

BASE = "https://api.printify.com/v1/catalog"


def _safe(value, length=120):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", str(value or "")).strip()[:length]


def _headers():
    token = os.getenv("PRINTIFY_API_TOKEN", "").strip()
    if not token:
        raise ProviderProbeError("Thiếu PRINTIFY_API_TOKEN trong .env.")
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "Warmistry-POD-Manager/1.0 (readonly-catalog)",
    }


def _positive_id(value, name):
    code = str(value or "").strip()
    if not code.isascii() or not code.isdecimal() or len(code) > 12 or int(code) < 1:
        raise ProviderProbeError(f"{name} phải là số nguyên dương hợp lệ.")
    return int(code)


def search_blueprints(keyword, max_matches=20):
    keyword = (keyword or "").strip()
    if not 2 <= len(keyword) <= 60:
        raise ProviderProbeError("Từ khóa phải dài 2–60 ký tự.")
    if not 1 <= max_matches <= 40:
        raise ProviderProbeError("max_matches phải nằm trong khoảng 1–40.")
    response = _get_json(f"{BASE}/blueprints.json", _headers())
    if not isinstance(response, list):
        raise ProviderProbeError("Printify trả Catalog không phải danh sách Blueprint.")
    matches = []
    for blueprint in response:
        if not isinstance(blueprint, dict):
            continue
        bp_id = blueprint.get("id")
        if not isinstance(bp_id, int) or bp_id <= 0:
            continue
        title = _safe(blueprint.get("title"), 120)
        brand = _safe(blueprint.get("brand"), 70)
        model = _safe(blueprint.get("model"), 50)
        if keyword.casefold() not in " ".join((title, brand, model)).casefold():
            continue
        matches.append({
            "blueprint_id": bp_id,
            "title": title,
            "brand": brand,
            "model": model,
        })
        if len(matches) >= max_matches:
            break
    return {
        "keyword": _safe(keyword, 60),
        "blueprints_in_response": len(response),
        "matches": matches,
        "may_have_more": len(matches) >= max_matches,
        "verified_for_production": False,
    }


def inspect_blueprint(blueprint_id, provider_id=None):
    blueprint_id = _positive_id(blueprint_id, "Blueprint ID")
    headers = _headers()
    blueprint = _get_json(f"{BASE}/blueprints/{blueprint_id}.json", headers)
    if not isinstance(blueprint, dict) or blueprint.get("id") != blueprint_id:
        raise ProviderProbeError("Blueprint ID không khớp với dữ liệu Printify.")
    providers = _get_json(
        f"{BASE}/blueprints/{blueprint_id}/print_providers.json", headers
    )
    if not isinstance(providers, list):
        raise ProviderProbeError("Danh sách Print Providers không hợp lệ.")
    safe_providers = []
    for p in providers:
        if not isinstance(p, dict) or not isinstance(p.get("id"), int):
            continue
        safe_providers.append({
            "id": p["id"],
            "title": _safe(p.get("title"), 90),
        })
    chosen = None
    variants = []
    if provider_id is not None:
        provider_id = _positive_id(provider_id, "Print Provider ID")
        if not any(p["id"] == provider_id for p in safe_providers):
            raise ProviderProbeError("Print Provider ID không thuộc Blueprint.")
        raw = _get_json(
            f"{BASE}/blueprints/{blueprint_id}/print_providers/"
            f"{provider_id}/variants.json",
            headers, params={"show-out-of-stock": 1},
        )
        if isinstance(raw, dict):
            rows = raw.get("variants")
        else:
            rows = raw
        if not isinstance(rows, list):
            raise ProviderProbeError(
                "Printify trả cấu trúc Variants khác dự kiến; cần đối chiếu Docs."
            )
        chosen = provider_id
        for row in rows[:50]:
            if not isinstance(row, dict):
                continue
            variants.append({
                "id": _safe(row.get("id"), 30),
                "title": _safe(row.get("title"), 130),
                "options": _safe(", ".join(str(x) for x in (row.get("options") or [])[:8])
                                 if isinstance(row.get("options"), list) else "", 100),
                "in_stock": row.get("is_available"),
            })
    return {
        "blueprint_id": blueprint_id,
        "title": _safe(blueprint.get("title"), 130),
        "brand": _safe(blueprint.get("brand"), 70),
        "model": _safe(blueprint.get("model"), 60),
        "providers": safe_providers,
        "provider_id": chosen,
        "variants": variants,
        "verified_for_production": False,
    }
