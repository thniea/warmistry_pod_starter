"""Read-only fulfillment details from Shopify Order GraphQL.

Provides (1) basic Shopify order/fulfillments using read_orders,
and (2) fulfillment-order request status if optional fulfillment-order scopes
are granted. It is NOT a Teeinblue production-state source.
No PII is queried or returned, and no Shopify writes are made.
"""
import os
import requests


class ShopifyFulfillmentReadError(Exception):
    """Error without token, contact or response-body exposure."""


BASE_QUERY = """
query WarmistryOrderFulfillments($id: ID!) {
  order(id: $id) {
    id name displayFinancialStatus displayFulfillmentStatus
    fulfillments(first: 50) {
      id status
      trackingInfo(first: 50) { number }
    }
  }
}
"""

FO_QUERY = """
query WarmistryFulfillmentOrders($id: ID!) {
  order(id: $id) {
    id
    fulfillmentOrders(first: 100) {
      nodes {
        id status requestStatus
        assignedLocation { name }
      }
      pageInfo { hasNextPage }
    }
  }
}
"""


def _graphql(shop, version, token, query, order_gid):
    try:
        response = requests.post(
            f"https://{shop}/admin/api/{version}/graphql.json",
            headers={
                "X-Shopify-Access-Token": token,
                "Content-Type": "application/json",
            },
            json={"query": query, "variables": {"id": order_gid}},
            timeout=25,
        )
        if not response.ok:
            raise ShopifyFulfillmentReadError(
                f"Shopify GraphQL HTTP {response.status_code}."
            )
        result = response.json()
        if not isinstance(result, dict):
            raise ShopifyFulfillmentReadError("Shopify trả JSON không hợp lệ.")
        return result
    except (requests.RequestException, ValueError) as exc:
        raise ShopifyFulfillmentReadError(
            "Không thể đọc Shopify API hoặc JSON không hợp lệ."
        ) from exc


def get_fulfillment_snapshot(order_gid):
    if not isinstance(order_gid, str) or not order_gid.startswith("gid://shopify/Order/"):
        raise ShopifyFulfillmentReadError("Shopify Order GID không hợp lệ.")
    shop = os.getenv("SHOPIFY_SHOP", "").strip()
    client_id = os.getenv("SHOPIFY_CLIENT_ID", "").strip()
    client_secret = os.getenv("SHOPIFY_CLIENT_SECRET", "").strip()
    version = os.getenv("SHOPIFY_API_VERSION", "2026-10").strip()
    if not (shop.endswith(".myshopify.com") and client_id and client_secret):
        raise ShopifyFulfillmentReadError("Thiếu cấu hình Shopify trong .env.")
    try:
        auth = requests.post(
            f"https://{shop}/admin/oauth/access_token",
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
            }, timeout=20,
        )
        if not auth.ok:
            raise ShopifyFulfillmentReadError(
                f"Không xác thực được Shopify (HTTP {auth.status_code})."
            )
        token = auth.json().get("access_token")
        if not token:
            raise ShopifyFulfillmentReadError("Shopify chưa cấp access token.")
    except (requests.RequestException, ValueError) as exc:
        raise ShopifyFulfillmentReadError("Lỗi kết nối xác thực Shopify.") from exc

    base = _graphql(shop, version, token, BASE_QUERY, order_gid)
    if base.get("errors"):
        raise ShopifyFulfillmentReadError(
            "Không đọc được trạng thái Order/Fulfillments. Kiểm tra read_orders."
        )
    order = (base.get("data") or {}).get("order")
    if not order or order.get("id") != order_gid:
        raise ShopifyFulfillmentReadError("Không thấy đơn trong phạm vi Shopify API.")

    fulfillments = order.get("fulfillments") or []
    if not isinstance(fulfillments, list):
        raise ShopifyFulfillmentReadError("Dữ liệu Fulfillments không đúng định dạng.")
    if len(fulfillments) >= 50:
        # A 50-record limit should not silently be interpreted as exhaustive.
        raise ShopifyFulfillmentReadError(
            "Đơn có từ 50 Fulfillments; cần hỗ trợ phân trang trước khi đánh giá."
        )
    tracking_count = sum(
        sum(bool(t.get("number")) for t in f.get("trackingInfo") or []
            if isinstance(t, dict))
        for f in fulfillments if isinstance(f, dict)
    )
    fulfillment_statuses = [
        str(f.get("status") or "UNKNOWN")[:40] for f in fulfillments
        if isinstance(f, dict)
    ]
    # Probe expanded FO scopes independently: lack of access must not hide
    # basic order fulfillment data that is available with read_orders.
    fo_scope = "UNAVAILABLE"
    fulfillment_orders = []
    fo = _graphql(shop, version, token, FO_QUERY, order_gid)
    if not fo.get("errors"):
        fo_order = (fo.get("data") or {}).get("order")
        conn = (fo_order or {}).get("fulfillmentOrders") or {}
        if fo_order and fo_order.get("id") == order_gid and isinstance(conn, dict):
            raw_nodes = conn.get("nodes") or []
            has_more = (conn.get("pageInfo") or {}).get("hasNextPage")
            if isinstance(raw_nodes, list) and not has_more:
                fo_scope = "ACCESSIBLE_PARTIAL_SCOPE"
                fulfillment_orders = [
                    {
                        "status": str(n.get("status") or "UNKNOWN")[:40],
                        "request_status": str(n.get("requestStatus") or "UNKNOWN")[:40],
                        "location": str(
                            ((n.get("assignedLocation") or {}).get("name") or "Unknown")
                        )[:100],
                    }
                    for n in raw_nodes if isinstance(n, dict)
                ]
            else:
                fo_scope = "PAGINATION_INCOMPLETE"
    return {
        "name": str(order.get("name") or "")[:60],
        "financial_status": str(order.get("displayFinancialStatus") or "UNKNOWN")[:40],
        "fulfillment_status": str(order.get("displayFulfillmentStatus") or "UNKNOWN")[:40],
        "fulfillment_count": len(fulfillments),
        "fulfillment_statuses": fulfillment_statuses,
        "tracking_count": tracking_count,
        "fulfillment_order_access": fo_scope,
        "fulfillment_orders": fulfillment_orders,
    }
