"""Opt-in read-only supplier diagnostics; never store keys or PII."""
import os
from .provider_api import check_printify, check_printway, ProviderProbeError, _get_json
from .teeinblue_readonly import fetch_order_structure, TeeinblueReadError
from .production_readiness import connector_inventory

PROBES = ("PRINTIFY", "DREAMSHIP", "PRINTWAY", "TEEINBLUE")


def connection_status():
    """Configuration is NOT equivalent to validated authentication."""
    return [{**c, "code": c["provider"].upper(),
             "has_live_check": c["provider"].upper() in PROBES}
            for c in connector_inventory()]


def check_dreamship():
    """Small, fixed Dreamship v1 GET /shops/ probe."""
    token = os.getenv("DREAMSHIP_API_KEY", "").strip()
    if not token:
        raise ProviderProbeError("Chưa có DREAMSHIP_API_KEY trong .env.")
    response = _get_json(
        "https://api.dreamship.com/v1/shops/",
        {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "Warmistry-POD-Manager/1.0 (read-only diagnostic)",
        },
        params={"limit": 1, "page": 1},
    )
    if isinstance(response, list):
        shops = response
    elif isinstance(response, dict):
        shops = response.get("results")
        if not isinstance(shops, list):
            shops = response.get("data")
    else:
        shops = None
    if not isinstance(shops, list):
        raise ProviderProbeError(
            "Dreamship trả JSON nhưng cấu trúc shops chưa xác minh; "
            "không kết luận token hợp lệ."
        )
    return {"kind": "READ_ENDPOINT_OK",
            "summary": "Dreamship GET /v1/shops/ trả danh sách.",
            "metadata": f"Số shop trang đầu (limit=1): {len(shops)}.",
            "production_ready": False}


def run_readonly_probe(provider_code, *, order_ref=""):
    """Called only on explicit staff action, never in background."""
    if provider_code not in PROBES:
        raise ProviderProbeError("API không thuộc danh sách cho phép.")
    if provider_code == "PRINTIFY":
        result = check_printify()
        return {
            "kind": "READ_ENDPOINT_OK",
            "summary": "Printify GET shops trả danh sách hợp lệ.",
            "metadata": f"Số shops: {result['shops_in_response']}.",
            "production_ready": False,
        }
    if provider_code == "DREAMSHIP":
        return check_dreamship()
    if provider_code == "PRINTWAY":
        result = check_printway()
        return {
            "kind": "READ_SCHEMA_NEEDS_CONFIRMATION",
            "summary": "Printway v3 phản hồi JSON theo thử nghiệm catalog hiện có.",
            "metadata": (
                "Số sản phẩm trang đầu: "
                + (str(result["first_page_count"])
                   if result["first_page_count"] is not None else "chưa xác định")
                + ". Cần đối chiếu schema v3 theo tài khoản."
            ),
            "production_ready": False,
        }
    if not isinstance(order_ref, str) or not order_ref.strip():
        raise ProviderProbeError("Cần cung cấp mã đơn Teeinblue để GET có kiểm soát.")
    try:
        result = fetch_order_structure(order_ref.strip())
    except TeeinblueReadError as exc:
        raise ProviderProbeError(str(exc)) from exc
    return {
        "kind": "READ_STRUCTURE_ONLY",
        "summary": "Teeinblue Seller API trả JSON cho mã đơn.",
        "metadata": (
            f"Kiểu: {result['kind']}; số mục cấp đầu: "
            f"{result.get('fields', result.get('records'))}. "
            "Không suy đoán nhà in Product Base."
        ),
        "production_ready": False,
    }
