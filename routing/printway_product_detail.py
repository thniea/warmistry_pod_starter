"""Inspect one specific Printway product, without order creation.

POST /products/detail is a READ operation in Printway v3 (body: {"code": ...}).
It must never be confused with POST /orders/create. No refresh-token logic.
Response fields are treated as unverified vendor claims until checked by staff.
"""
import os
import re
import requests

from .provider_api import ProviderProbeError


def _safe(value, size=100):
    return re.sub(
        r"[\x00-\x1f\x7f-\x9f]+",
        " ",
        str(value if value is not None else ""),
    ).strip()[:size]


def inspect_printway_product(code):
    code = str(code or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{2,32}", code):
        raise ProviderProbeError("Product Code chỉ được chứa 2–32 chữ/số, dấu - hoặc _.")
    token = os.getenv("PRINTWAY_ACCESS_TOKEN", "").strip()
    if not token:
        raise ProviderProbeError("Chưa cấu hình PRINTWAY_ACCESS_TOKEN trong .env.")

    # Printway SDK v3 documents product detail as POST; endpoint only retrieves
    # catalog metadata, unlike POST /orders/create which creates real orders.
    url = "https://apis.printway.io/v3/products/detail"
    try:
        response = requests.post(
            url,
            headers={
                "pw-access-token": token,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "Warmistry-POD-Manager/1.0 (catalog read)",
            },
            json={"code": code},
            timeout=20,
            allow_redirects=False,
        )
    except requests.Timeout as exc:
        raise ProviderProbeError("Printway Product Detail hết thời gian chờ.") from exc
    except requests.RequestException as exc:
        raise ProviderProbeError(
            "Không kết nối được Printway Product Detail API."
        ) from exc
    if response.status_code in (301, 302, 303, 307, 308):
        raise ProviderProbeError("API trả redirect, đã chặn an toàn.")
    if response.status_code in (401, 403):
        raise ProviderProbeError(
            f"Access Token hoặc quyền Product Detail chưa hợp lệ (HTTP {response.status_code})."
        )
    if not response.ok:
        raise ProviderProbeError(
            f"Printway Product Detail trả HTTP {response.status_code}; "
            "không in nội dung phản hồi."
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise ProviderProbeError("Printway Product Detail không trả JSON.") from exc
    if not isinstance(payload, dict):
        raise ProviderProbeError("JSON trả về không có định dạng object.")
    if payload.get("success") is False:
        raise ProviderProbeError("Printway từ chối yêu cầu Product Detail.")
    product = payload.get("data")
    if not isinstance(product, dict):
        raise ProviderProbeError(
            "Printway trả dữ liệu chi tiết khác với cấu trúc dự kiến; "
            "cần đối chiếu API Docs của tài khoản."
        )
    returned_code = _safe(product.get("code"), 32).upper()
    if returned_code != code:
        raise ProviderProbeError(
            "Mã sản phẩm trả về khác Product Code yêu cầu, không dùng để mapping."
        )
    variants = product.get("variants")
    if not isinstance(variants, list):
        raise ProviderProbeError(
            "Phản hồi không có danh sách variants phù hợp, "
            "chưa thể xác định khả năng sản xuất."
        )
    summarized = []
    for variant in variants[:60]:
        if not isinstance(variant, dict):
            continue
        attrs = variant.get("attributes") or []
        if not isinstance(attrs, list):
            attrs = []
        locations = variant.get("locations") or []
        if not isinstance(locations, list):
            locations = []
        locs = []
        for loc in locations[:12]:
            if not isinstance(loc, dict):
                continue
            areas = loc.get("print_areas") or []
            if not isinstance(areas, list):
                areas = []
            locs.append({
                "name": _safe(loc.get("name"), 70),
                "made_in_location": _safe(loc.get("made_in_location"), 60),
                "product_locations": [
                    _safe(x, 45) for x in (loc.get("product_location") or [])[:8]
                ] if isinstance(loc.get("product_location"), list) else [],
                "areas": [
                    {
                        "key": _safe(area.get("key"), 45),
                        "name": _safe(area.get("area"), 60),
                        "width": _safe(area.get("width"), 30),
                        "height": _safe(area.get("height"), 30),
                        "resolution": _safe(area.get("resolution"), 30),
                        "file_format": _safe(area.get("file_format"), 45),
                    }
                    for area in areas[:12] if isinstance(area, dict)
                ],
            })
        summarized.append({
            "variant_title": _safe(variant.get("variant_title"), 110),
            "variant_id": _safe(variant.get("variant_id"), 60),
            "item_sku": _safe(variant.get("item_sku"), 90),
            "availability": _safe(variant.get("availability"), 60),
            "attributes": [
                f"{_safe(a.get('name'), 40)}={_safe(a.get('value'), 60)}"
                for a in attrs[:12] if isinstance(a, dict)
            ],
            "locations": locs,
        })
    return {
        "code": returned_code,
        "name": _safe(product.get("product_name"), 120),
        "variant_count": len(variants),
        "variants": summarized,
        "truncated": len(variants) > 60,
        "verified_for_production": False,
    }
