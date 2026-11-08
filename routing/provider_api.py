"""Safe, read-only provider connection probes.

Printify: official API v1; Bearer personal access token.
Printway: API v3; 'pw-access-token' header. Printway endpoints are based on
public v3 integration references and must be verified against the merchant's
actual API documentation/response before relying on product data.

Never create/modify orders, webhooks, shops, products or tracking. Never print
keys, response bodies, customer data or order details.
"""
import os
import requests


class ProviderProbeError(Exception):
    """A non-sensitive error safe to show to operators."""


def _get_json(url, headers, params=None):
    try:
        response = requests.get(
            url,
            headers=headers,
            params=params,
            timeout=20,
            allow_redirects=False,
        )
    except requests.Timeout as exc:
        raise ProviderProbeError("API hết thời gian chờ (20 giây).") from exc
    except requests.RequestException as exc:
        raise ProviderProbeError("Không thể kết nối API. Kiểm tra Internet/DNS.") from exc

    if response.status_code in (301, 302, 303, 307, 308):
        raise ProviderProbeError("API chuyển hướng (redirect); yêu cầu bị chặn an toàn.")
    if response.status_code in (401, 403):
        raise ProviderProbeError(
            f"API từ chối token hoặc không đủ quyền (HTTP {response.status_code})."
        )
    if response.status_code == 429:
        raise ProviderProbeError("API giới hạn số request (429); thử lại sau.")
    if not response.ok:
        raise ProviderProbeError(
            f"API trả HTTP {response.status_code}. "
            "Không in response body để tránh rò rỉ dữ liệu."
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderProbeError("API không trả về JSON hợp lệ.") from exc
    if not isinstance(data, (dict, list)):
        raise ProviderProbeError("API trả JSON không thuộc object/list.")
    if isinstance(data, dict):
        if data.get("success") is False or data.get("status") in (False, "error", "ERROR"):
            raise ProviderProbeError(
                "API trả HTTP thành công nhưng thông báo thất bại trong JSON."
            )
        # A provider may encode failure as status=401/403/500 inside HTTP 200.
        status = data.get("status")
        if isinstance(status, int) and 400 <= status <= 599:
            raise ProviderProbeError(
                f"API trả trạng thái nghiệp vụ lỗi {status}."
            )
    return data


def check_printify(shop_id=None):
    token = os.getenv("PRINTIFY_API_TOKEN", "").strip()
    if not token:
        raise ProviderProbeError(
            "Chưa có PRINTIFY_API_TOKEN trong .env. "
            "Tạo token chỉ đọc tại Printify → Profile → Connections."
        )
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "Warmistry-POD-Manager/1.0 (read-only diagnostics)",
    }
    shops = _get_json("https://api.printify.com/v1/shops.json", headers)
    if not isinstance(shops, list):
        raise ProviderProbeError(
            "Printify shops API không trả danh sách; chưa thể xác minh kết nối."
        )
    details = []
    for shop in shops[:30]:
        if not isinstance(shop, dict):
            continue
        ident = shop.get("id")
        title = shop.get("title")
        details.append({
            "shop_id": str(ident)[:25] if ident is not None else "-",
            "title": str(title or "(không có tên)")[:70],
        })
    result = {
        "shops_in_response": len(shops),
        "shops": details,
        "product_count_page": None,
    }
    if shop_id is not None:
        code = str(shop_id).strip()
        if not code.isdecimal() or not 1 <= len(code) <= 18:
            raise ProviderProbeError("shop_id phải là số nguyên dương.")
        if not any(str(x.get("id")) == code for x in shops if isinstance(x, dict)):
            raise ProviderProbeError(
                "Shop ID không có trong danh sách shop trả về; dừng an toàn."
            )
        products = _get_json(
            f"https://api.printify.com/v1/shops/{code}/products.json",
            headers,
            params={"limit": 1, "page": 1},
        )
        if not isinstance(products, dict) or not isinstance(products.get("data"), list):
            raise ProviderProbeError(
                "Printify Products API không trả danh sách data hợp lệ."
            )
        result["product_count_page"] = len(products["data"])
    return result


def check_printway():
    token = os.getenv("PRINTWAY_ACCESS_TOKEN", "").strip()
    if not token:
        raise ProviderProbeError(
            "Chưa có PRINTWAY_ACCESS_TOKEN trong .env. "
            "Cần xác minh token v3 riêng, không tự thu hồi token Teeinblue."
        )
    headers = {
        "pw-access-token": token,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "Warmistry-POD-Manager/1.0 (read-only diagnostics)",
    }
    products = _get_json(
        "https://apis.printway.io/v3/products/list",
        headers,
        params={"limit": 1, "page": 1},
    )
    if isinstance(products, dict):
        possible = products.get("data")
        if isinstance(possible, list):
            count = len(possible)
        elif isinstance(possible, dict):
            rows = possible.get("data")
            if not isinstance(rows, list):
                rows = possible.get("products")
            count = len(rows) if isinstance(rows, list) else None
        else:
            count = None
    elif isinstance(products, list):
        count = len(products)
    else:
        count = None
    # Do not mistake an arbitrary HTTP 200 JSON error for a valid credential.
    if isinstance(products, dict):
        auth_evidence = (
            products.get("success") is True
            or products.get("status") in (200, "success", "SUCCESS")
            or isinstance(products.get("data"), (list, dict))
        )
    else:
        auth_evidence = isinstance(products, list)
    if not auth_evidence:
        raise ProviderProbeError(
            "Printway trả JSON nhưng chưa có bằng chứng xác thực hợp lệ. "
            "Cần đối chiếu response schema API v3 trong tài khoản."
        )
    return {
        "http_json_valid": True,
        "first_page_count": count,
        "catalog_compatible_verified": False,
    }
