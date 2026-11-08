"""Read-only Printway product catalog search with bounded pagination.

Printway v3 API response contract: data[] rows with product_name, code,
variants[].variant_title / item_sku / variant_id / locations[].print_areas[].
For diagnostic use only, not proof of manufacturing compatibility.
"""
import os
import re

from .provider_api import _get_json, ProviderProbeError


def _clean(value, width=110):
    # Prevent terminal control escapes from API-provided catalog strings.
    value = str(value if value is not None else "")
    return re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", value).strip()[:width]


def _rows_in_response(payload):
    if isinstance(payload, dict):
        rows = payload.get("data")
        if isinstance(rows, dict):
            rows = rows.get("data") or rows.get("products")
    else:
        rows = payload
    if not isinstance(rows, list):
        raise ProviderProbeError(
            "Printway không trả danh sách sản phẩm theo định dạng dự kiến; "
            "cần kiểm tra tài liệu API v3 trước khi ánh xạ."
        )
    return rows


def search_printway_catalog(keyword, max_pages=3, max_matches=20):
    """GET catalog only, return non-sensitive, locally matched product fields.

    Limits page count and stops when Printway returns repeat pages, to avoid
    infinite loops if a server ignores query pagination. No DB writes.
    """
    needle = (keyword or "").strip().casefold()
    if len(needle) < 2 or len(needle) > 60:
        raise ProviderProbeError("Từ khóa phải có từ 2 đến 60 ký tự.")
    if not 1 <= max_pages <= 10 or not 1 <= max_matches <= 40:
        raise ProviderProbeError("Giới hạn: max_pages 1–10, max_matches 1–40.")
    token = os.getenv("PRINTWAY_ACCESS_TOKEN", "").strip()
    if not token:
        raise ProviderProbeError("Chưa cấu hình PRINTWAY_ACCESS_TOKEN trong .env.")
    headers = {
        "pw-access-token": token,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "Warmistry-POD-Manager/1.0 (read-only catalog)",
    }
    matched = []
    seen = set()
    prev_page_signature = None
    pages = 0
    examined = 0
    for page in range(1, max_pages + 1):
        # The server-side search can be ignored; ALWAYS apply a local keyword filter.
        payload = _get_json(
            "https://apis.printway.io/v3/products/list",
            headers,
            params={"page": page, "limit": 20, "search": keyword.strip()},
        )
        rows = _rows_in_response(payload)
        pages += 1
        if not rows:
            break
        # Deduplicate and exit on repeated pages (some servers ignore page/limit).
        signatures = tuple(
            (str(row.get("code") or row.get("_id") or row.get("product_name") or ""))
            for row in rows if isinstance(row, dict)
        )
        if signatures == prev_page_signature:
            break
        prev_page_signature = signatures
        new = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            code = _clean(row.get("code") or row.get("_id") or "")
            if not code or code in seen:
                continue
            seen.add(code)
            new += 1
            examined += 1
            title = _clean(row.get("product_name") or row.get("name") or "")
            variants = row.get("variants") or []
            if not isinstance(variants, list):
                variants = []
            found_variants = []
            for variant in variants[:150]:
                if not isinstance(variant, dict):
                    continue
                variant_title = _clean(variant.get("variant_title") or "")
                item_sku = _clean(variant.get("item_sku") or "", 80)
                variant_id = _clean(variant.get("variant_id") or "", 80)
                if needle in variant_title.casefold() or needle in item_sku.casefold():
                    found_variants.append({
                        "variant_title": variant_title,
                        "item_sku": item_sku,
                        "variant_id": variant_id,
                    })
            product_match = needle in title.casefold() or needle in code.casefold()
            if product_match or found_variants:
                matched.append({
                    "code": code,
                    "name": title,
                    "variant_count_in_response": len(variants),
                    "matched_variants": found_variants[:8],
                    "note": (
                        "Tên/mã khớp từ khóa; cần kiểm tra thông số Glass/Ceramic "
                        "và print areas trong detail API."
                    ),
                })
                if len(matched) >= max_matches:
                    break
        if len(matched) >= max_matches or not new:
            break
        if isinstance(payload, dict):
            max_page = payload.get("totalPage")
            if isinstance(max_page, int) and max_page > 0 and page >= max_page:
                break
    return {
        "keyword": _clean(keyword, 60),
        "pages": pages,
        "examined": examined,
        "matches": matched,
        "truncated": len(matched) >= max_matches or pages >= max_pages,
        "verified_for_production": False,
    }
