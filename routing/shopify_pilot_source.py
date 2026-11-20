"""Fresh Shopify recipient/order read for an explicitly selected pilot.

Protected customer fields are fetched only on demand, in memory. No raw
response, address, email, phone, token or GraphQL error body is logged/stored.
Only the fixed configured *.myshopify.com host and GraphQL read are allowed.
"""
import os
import re
import requests

from .provider_api import ProviderProbeError


QUERY = """
query WarmistryPilotRecipient($id: ID!) {
  order(id: $id) {
    id name displayFinancialStatus displayFulfillmentStatus cancelledAt email phone
    shippingAddress {
      firstName lastName address1 address2 city provinceCode zip countryCodeV2 phone
    }
    lineItems(first: 100) {
      nodes { id quantity currentQuantity customAttributes { key value } }
      pageInfo { hasNextPage }
    }
    fulfillments(first: 50) { id status trackingInfo(first: 50) { number } }
    fulfillmentOrders(first: 100) {
      nodes { id status requestStatus }
      pageInfo { hasNextPage }
    }
  }
}
"""


def _str(value, max_length=250):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or len(value) > max_length or any(ord(c) < 32 or ord(c) == 127 for c in value):
        return ""
    return value


def _exact_connection(value, name):
    if not isinstance(value, dict):
        raise ProviderProbeError(f"Shopify thiếu {name}.")
    page = value.get("pageInfo")
    nodes = value.get("nodes")
    if not isinstance(page, dict) or page.get("hasNextPage") is not False or not isinstance(nodes, list):
        raise ProviderProbeError(f"Shopify chưa đọc đầy đủ {name}; khóa pilot.")
    if not all(isinstance(x, dict) for x in nodes):
        raise ProviderProbeError(f"Shopify trả {name} không hợp lệ.")
    return nodes


def normalize_pilot_order(payload, line, *, allow_multiple_units=False, additional_lines=(), allow_other_lines=False):
    order = payload
    if (not isinstance(order, dict) or order.get("id") != line.order.shopify_order_gid
            or order.get("name") != line.order.order_name):
        raise ProviderProbeError("Shopify trả đơn không khớp ID/mã đơn.")
    if (order.get("displayFinancialStatus") != "PAID"
            or order.get("displayFulfillmentStatus") not in ("UNFULFILLED", "NOT_FULFILLED")
            or "cancelledAt" not in order or order["cancelledAt"] is not None):
        raise ProviderProbeError("Shopify không còn PAID/UNFULFILLED hoặc đơn đã hủy.")
    fulfillments = order.get("fulfillments")
    if not isinstance(fulfillments, list) or fulfillments:
        raise ProviderProbeError("Shopify có Fulfillment hoặc không đọc được; khóa pilot.")
    fos = _exact_connection(order.get("fulfillmentOrders"), "Fulfillment Orders")
    # Partial/missing location visibility is not proof of no fulfillment.
    if not fos or any(x.get("status") not in ("OPEN", "SCHEDULED")
                     or x.get("requestStatus") != "UNSUBMITTED" for x in fos):
        raise ProviderProbeError("Fulfillment Orders chưa ở trạng thái chưa gửi an toàn.")
    lines = _exact_connection(order.get("lineItems"), "dòng hàng")
    expected_lines = (line, *additional_lines)
    by_id = {row.get("id"): row for row in lines}
    expected_ids = {expected.shopify_line_gid for expected in expected_lines}
    if (
        len(expected_ids) != len(expected_lines)
        or len(by_id) != len(lines)
        or not expected_ids.issubset(by_id)
        or (not allow_other_lines and expected_ids != by_id.keys())
    ):
        raise ProviderProbeError("Các dòng Shopify hiện tại không khớp nhóm đã duyệt.")
    for expected in expected_lines:
        row = by_id[expected.shopify_line_gid]
        if type(row.get("quantity")) is not int or type(row.get("currentQuantity")) is not int:
            raise ProviderProbeError("Shopify không trả số lượng hợp lệ.")
        if not (row["quantity"] == row["currentQuantity"] == expected.quantity > 0):
            raise ProviderProbeError("Số lượng Shopify đã thay đổi hoặc không hợp lệ.")
        if not allow_multiple_units and expected.quantity != 1:
            raise ProviderProbeError("Pilot Printify chỉ hỗ trợ số lượng một.")
        attrs = row.get("customAttributes")
        if not isinstance(attrs, list) or not all(isinstance(x, dict) for x in attrs):
            raise ProviderProbeError("Shopify thiếu thuộc tính Teeinblue của dòng.")
        def exactly(key):
            values = [x.get("value") for x in attrs if x.get("key") == key]
            return values[0] if len(values) == 1 else None
        designs = [x.get("value") for x in attrs
                   if isinstance(x.get("key"), str) and x["key"].startswith("_tib_design_link")
                   and x.get("value")]
        if (not expected.customization_id or exactly("_customization_id") != expected.customization_id
                or not expected.fulfilled_sku or exactly("_tib_fulfilled_sku") != expected.fulfilled_sku
                or designs != [expected.design_url] or not expected.design_url):
            raise ProviderProbeError("Customization, SKU hoặc file in Shopify đã đổi/không duy nhất.")
    address = order.get("shippingAddress")
    if not isinstance(address, dict):
        raise ProviderProbeError("Shopify không trả địa chỉ giao hàng; cần quyền dữ liệu khách phù hợp.")
    result = {
        "first_name": _str(address.get("firstName"), 100),
        "last_name": _str(address.get("lastName"), 100),
        "address1": _str(address.get("address1")),
        "address2": _str(address.get("address2")),
        "city": _str(address.get("city"), 100),
        "region": _str(address.get("provinceCode"), 20),
        "zip": _str(address.get("zip"), 20),
        "country": _str(address.get("countryCodeV2"), 2),
        "email": _str(order.get("email"), 254),
        "phone": _str(address.get("phone") or order.get("phone"), 40),
    }
    # First pilot intentionally restricted to the verified US/USD corridor.
    if (result["country"] != "US" or not re.fullmatch(r"[A-Z]{2}", result["region"])
            or not re.fullmatch(r"[0-9]{5}(-[0-9]{4})?", result["zip"])):
        raise ProviderProbeError("Pilot Printify hiện chỉ hỗ trợ địa chỉ US hợp lệ.")
    if not all(result[k] for k in ("first_name", "last_name", "address1", "city", "email", "phone")):
        raise ProviderProbeError("Thiếu thông tin giao hàng bắt buộc; không tự bịa dữ liệu.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", result["email"]):
        raise ProviderProbeError("Email giao hàng không hợp lệ.")
    return result


def _json_response(response, label):
    if not 200 <= response.status_code < 300:
        raise ProviderProbeError(f"{label} HTTP {response.status_code}; không in response body.")
    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderProbeError(f"{label} không trả JSON.") from exc
    if not isinstance(data, dict):
        raise ProviderProbeError(f"{label} trả cấu trúc không hợp lệ.")
    return data


def read_pilot_recipient(line, *, allow_multiple_units=False, additional_lines=(), allow_other_lines=False):
    shop = os.getenv("SHOPIFY_SHOP", "").strip().lower()
    version = os.getenv("SHOPIFY_API_VERSION", "2026-10").strip()
    client = os.getenv("SHOPIFY_CLIENT_ID", "").strip()
    secret = os.getenv("SHOPIFY_CLIENT_SECRET", "").strip()
    if (not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.myshopify\.com", shop)
            or not re.fullmatch(r"20[0-9]{2}-(01|04|07|10)", version)
            or not client or not secret):
        raise ProviderProbeError("Thiếu cấu hình Shopify hợp lệ.")
    if not re.fullmatch(r"gid://shopify/Order/[0-9]{1,20}", line.order.shopify_order_gid):
        raise ProviderProbeError("Shopify Order GID không hợp lệ.")
    try:
        auth = _json_response(requests.post(
            f"https://{shop}/admin/oauth/access_token",
            data={"grant_type": "client_credentials", "client_id": client,
                  "client_secret": secret},
            timeout=20, allow_redirects=False,
        ), "Shopify OAuth")
        token = auth.get("access_token")
        if not isinstance(token, str) or not token:
            raise ProviderProbeError("Shopify chưa cấp access token.")
        result = _json_response(requests.post(
            f"https://{shop}/admin/api/{version}/graphql.json",
            headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"},
            json={"query": QUERY, "variables": {"id": line.order.shopify_order_gid}},
            timeout=25, allow_redirects=False,
        ), "Shopify GraphQL")
    except requests.RequestException as exc:
        raise ProviderProbeError("Không đọc được Shopify an toàn; không gửi đơn.") from exc
    if result.get("errors") or not isinstance(result.get("data"), dict):
        raise ProviderProbeError("Shopify thiếu quyền đọc đơn, Fulfillment Orders hoặc dữ liệu giao hàng.")
    return normalize_pilot_order(
        result["data"].get("order"), line, allow_multiple_units=allow_multiple_units,
        additional_lines=additional_lines, allow_other_lines=allow_other_lines,
    )
