"""Printify v2 official shipping method comparison (GET only).

Four method-specific GET endpoints are queried; 404 is treated as unavailable
and other errors fail closed. Filter exactly by variantId, country.code=US and
shippingType. No order creation or persistence, no PII.
"""
import os
import requests
from .provider_api import ProviderProbeError
from .printify_catalog import _positive_id

BASE = "https://api.printify.com/v2/catalog"
METHODS = ("economy", "standard", "priority", "express")


def _cost(detail):
    if not isinstance(detail, dict):
        return "N/A"
    value = detail.get("amount")
    currency = detail.get("currency")
    if type(value) is not int or value < 0 or currency != "USD":
        return "N/A"
    return f"{value / 100:.2f} USD"


def _safe_int(num):
    return type(num) is int and num >= 0


def _fetch_method(url, token):
    try:
        res = requests.get(
            url, headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.api+json, application/json",
                "User-Agent": "Warmistry-POD-Manager/1.0 (catalog GET only)",
            },
            timeout=20, allow_redirects=False,
        )
    except requests.Timeout as exc:
        raise ProviderProbeError("Printify Shipping v2 hết thời gian chờ.") from exc
    except requests.RequestException as exc:
        raise ProviderProbeError("Không kết nối được Printify Shipping v2.") from exc
    if res.status_code == 404:
        return None
    if res.status_code in (301, 302, 303, 307, 308):
        raise ProviderProbeError("Printify trả redirect, đã chặn.")
    if res.status_code in (401, 403):
        raise ProviderProbeError(
            f"Printify từ chối token/không đủ quyền (HTTP {res.status_code})."
        )
    if not res.ok:
        raise ProviderProbeError(
            f"Printify Shipping v2 lỗi HTTP {res.status_code}; "
            "không in response body."
        )
    try:
        body = res.json()
    except ValueError as exc:
        raise ProviderProbeError("Printify Shipping v2 không trả JSON.") from exc
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise ProviderProbeError("Printify Shipping v2 trả JSON khác schema dự kiến.")
    return body["data"]


def inspect_printify_shipping_methods(blueprint_id, provider_id, variant_id):
    blueprint = _positive_id(blueprint_id, "Blueprint ID")
    provider = _positive_id(provider_id, "Print Provider ID")
    variant = _positive_id(variant_id, "Variant ID")
    token = os.getenv("PRINTIFY_API_TOKEN", "").strip()
    if not token:
        raise ProviderProbeError("Thiếu PRINTIFY_API_TOKEN trong .env.")
    details = []
    for method in METHODS:
        url = (f"{BASE}/blueprints/{blueprint}/print_providers/{provider}"
               f"/shipping/{method}.json")
        records = _fetch_method(url, token)
        if records is None:
            details.append({"method": method, "status": "NOT_AVAILABLE",
                            "rates": []})
            continue
        selected = []
        for row in records:
            if not isinstance(row, dict):
                continue
            attrs = row.get("attributes")
            if not isinstance(attrs, dict):
                continue
            country = attrs.get("country")
            if not isinstance(country, dict) or country.get("code") != "US":
                continue
            if str(attrs.get("variantId")) != str(variant):
                continue
            if attrs.get("shippingType") != method:
                continue
            shipping = attrs.get("shippingCost")
            if not isinstance(shipping, dict):
                continue
            handling = attrs.get("handlingTime")
            if not isinstance(handling, dict):
                handling = {}
            start, finish = handling.get("from"), handling.get("to")
            if not _safe_int(start):
                start = None
            if not _safe_int(finish):
                finish = None
            selected.append({
                "first_item": _cost(shipping.get("firstItem")),
                "additional_item": _cost(shipping.get("additionalItems")),
                "handling_from": start,
                "handling_to": finish,
            })
            if len(selected) >= 10:
                break
        details.append({
            "method": method,
            "status": "LISTED" if selected else "NO_US_VARIANT_PROFILE",
            "rates": selected,
        })
    return {
        "blueprint_id": blueprint,
        "provider_id": provider,
        "variant_id": variant,
        "methods": details,
        "can_dispatch": False,
    }
