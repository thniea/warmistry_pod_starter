"""Teeinblue *Seller* GET order/list client, no write endpoints.

Contracts grounded in the Teeinblue Seller API Orders documentation:
GET /openapi/v1/orders?s=...
GET /openapi/v1/orders/{orderId}?include_customization=true

The print-partner API is a different interface. Only numeric internal /
platform order IDs are accepted for direct detail lookup; a display order
name (e.g. WIT1236) must first be searched, not interpolated into the
detail path. Raw responses can contain addresses, customer photos and
design URLs: keep them in process memory and NEVER dump them in logs/UI.
"""
import os
import re
from urllib.parse import urlsplit

import requests

from .teeinblue_readonly import TeeinblueReadError


BASE = "https://api.teeinblue.com/openapi/v1/orders"
HTTP_ERRORS = {
    400: "Teeinblue từ chối tham số truy vấn (HTTP 400).",
    401: "Teeinblue từ chối API Key (HTTP 401).",
    403: "API Key thiếu quyền orders:read (HTTP 403).",
    404: "Teeinblue không tìm thấy đơn (HTTP 404).",
    429: "Teeinblue giới hạn tần suất API (HTTP 429).",
}


def _configured_template():
    """Require the pre-existing explicitly configured seller URL, no arbitrary hosts."""
    template = os.getenv("TEEINBLUE_ORDER_GET_URL_TEMPLATE", "").strip()
    if not template:
        raise TeeinblueReadError(
            "Thiếu TEEINBLUE_ORDER_GET_URL_TEMPLATE trong .env."
        )
    p = urlsplit(template)
    if (
        p.scheme != "https" or p.hostname != "api.teeinblue.com"
        or p.port is not None or p.username or p.password
        or p.path != "/openapi/v1/orders/{order_id}"
        or p.query or p.fragment
    ):
        raise TeeinblueReadError(
            "Chỉ chấp nhận endpoint Seller API GET /openapi/v1/orders/{order_id}."
        )
    return template


def _token():
    value = os.getenv("TEEINBLUE_API_KEY", "").strip()
    if not value:
        raise TeeinblueReadError("Chưa cấu hình TEEINBLUE_API_KEY trong .env.")
    return value


def _get(url, params=None):
    token = _token()
    try:
        response = requests.get(
            url, params=params,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "User-Agent": "Warmistry-POD/1.0 Seller-ReadOnly",
            },
            allow_redirects=False, timeout=20,
        )
    except requests.RequestException as exc:
        raise TeeinblueReadError(
            "Không kết nối được Teeinblue Seller API."
        ) from exc
    code = response.status_code
    if code in (301, 302, 303, 307, 308):
        raise TeeinblueReadError("API chuyển hướng; từ chối tự động redirect.")
    if code in HTTP_ERRORS:
        raise TeeinblueReadError(HTTP_ERRORS[code])
    if not response.ok:
        raise TeeinblueReadError(f"Teeinblue trả HTTP {code}; không ghi đơn.")
    try:
        data = response.json()
    except (ValueError, TypeError) as exc:
        raise TeeinblueReadError("API không trả JSON hợp lệ.") from exc
    if not isinstance(data, (dict, list)):
        raise TeeinblueReadError("API JSON không có cấu trúc object/list.")
    return data


def fetch_order_detail(order_id, *, include_customization=True):
    """Read ONE order, never create/cancel/fulfill. Only numeric IDs."""
    text = str(order_id).strip()
    if not re.fullmatch(r"[0-9]{1,20}", text):
        raise TeeinblueReadError(
            "Get order by ID yêu cầu ID số của Teeinblue hoặc nền tảng. "
            "Mã hiển thị WIT... cần tìm qua List orders trước."
        )
    template = _configured_template()
    return _get(
        template.replace("{order_id}", text),
        params={"include_customization": "true"}
        if include_customization else None,
    )


def search_orders_by_display_name(display_name):
    """Return at most ten safe identifiers from cursor-paginated GET /orders?s."""
    query = str(display_name or "").strip()
    if not re.fullmatch(r"[#A-Za-z0-9_-]{2,60}", query):
        raise TeeinblueReadError("Nhập mã đơn hiển thị hợp lệ (ví dụ WIT1236).")
    _configured_template()
    response = _get(BASE, params={"s": query})
    if isinstance(response, dict):
        rows = response.get("data")
    else:
        rows = response
    if not isinstance(rows, list):
        raise TeeinblueReadError(
            "Cấu trúc List orders chưa khớp tài liệu. Không tự suy đoán."
        )
    safe = []
    for item in rows[:100]:
        if not isinstance(item, dict):
            continue
        order_name = item.get("order_name")
        internal_id = item.get("id")
        if not isinstance(order_name, str):
            continue
        # Search may be fuzzy; NEVER show other orders' metadata in this UI.
        if order_name.lstrip("#").casefold() != query.lstrip("#").casefold():
            continue
        if not re.fullmatch(r"[0-9]{1,20}", str(internal_id)):
            continue
        platform = item.get("platform_order_id")
        platform_str = str(platform) if platform is not None else ""
        if platform_str and not re.fullmatch(r"[0-9]{1,20}", platform_str):
            platform_str = ""
        safe.append({
            "id": str(internal_id),
            "order_name": order_name[:65],
            "platform_order_id": platform_str,
        })
        if len(safe) == 10:
            break
    return safe
