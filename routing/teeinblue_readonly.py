"""Conservative Teeinblue merchant API probe.

The Teeinblue seller API supports read access to orders, but the exact
order-by-ID endpoint and payload shape must be confirmed from the merchant
API Docs before it is configured. The PRINT PARTNER API is a DIFFERENT API.

This client only makes GET to a precisely allowlisted teeinblue origin and
does not persist or print personal details. It does not infer fulfillment
state from unknown response keys.
"""
import os
from urllib.parse import urlsplit

import requests


class TeeinblueReadError(Exception):
    pass


def fetch_order_structure(order_ref):
    token = os.getenv("TEEINBLUE_API_KEY", "").strip()
    template = os.getenv("TEEINBLUE_ORDER_GET_URL_TEMPLATE", "").strip()
    shop = os.getenv("SHOPIFY_SHOP", "").strip()
    if not token:
        raise TeeinblueReadError(
            "Chưa đặt TEEINBLUE_API_KEY trong .env. Vào Teeinblue → Extras → Integrations."
        )
    if not template:
        raise TeeinblueReadError(
            "Chưa cấu hình endpoint Teeinblue seller API được xác minh trong "
            "TEEINBLUE_ORDER_GET_URL_TEMPLATE. Không dùng Print Partner API."
        )
    if not isinstance(order_ref, str) or not order_ref or not all(
        c.isalnum() or c in "#_-" for c in order_ref
    ):
        raise TeeinblueReadError("Mã đơn không hợp lệ.")
    if "{order_id}" not in template:
        raise TeeinblueReadError(
            "URL mẫu cần chứa {order_id} và được đối chiếu đúng tài liệu."
        )
    url = template.replace("{order_id}", order_ref.lstrip("#"))
    if "{shop}" in url:
        if not shop.endswith(".myshopify.com"):
            raise TeeinblueReadError("SHOPIFY_SHOP không hợp lệ.")
        url = url.replace("{shop}", shop)
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "api.teeinblue.com"
        or parsed.port is not None
        or parsed.username
        or parsed.password
        or not parsed.path.startswith("/openapi/v1/")
        or parsed.fragment
    ):
        raise TeeinblueReadError(
            "Chỉ cho phép HTTPS tại api.teeinblue.com/openapi/v1/..."
        )
    try:
        response = requests.get(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            timeout=20,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise TeeinblueReadError("Không kết nối được Teeinblue seller API.") from exc
    if response.status_code in (301, 302, 303, 307, 308):
        raise TeeinblueReadError("Teeinblue trả redirect; không tự động chuyển tiếp.")
    if response.status_code in (401, 403):
        raise TeeinblueReadError(
            f"Teeinblue từ chối token hoặc thiếu scope (HTTP {response.status_code})."
        )
    if response.status_code == 404:
        raise TeeinblueReadError(
            "Không tìm thấy đơn hoặc endpoint; hãy xác minh lại API Docs."
        )
    if not response.ok:
        raise TeeinblueReadError(f"Teeinblue trả HTTP {response.status_code}.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise TeeinblueReadError("Teeinblue không trả JSON.") from exc

    if not isinstance(payload, (dict, list)):
        raise TeeinblueReadError("JSON không có cấu trúc object/list.")
    # No attempt to parse a fulfillment status from unconfirmed fields.
    if isinstance(payload, list):
        return {"kind": "list", "records": len(payload)}
    return {"kind": "object", "fields": len(payload)}
