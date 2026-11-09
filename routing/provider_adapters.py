"""Provider-specific *contract preview* for synthetic Warmistry POD intents.

Strictly no provider transport, no real customer/address/artwork content, and no
valid Order Create request. Provider document links are reference only.

Each adapter is deliberately blocked: we have not established cancellation
at the original provider, actual print-ready files, recipient approval,
merchant-specific catalog equivalence, or a live idempotency strategy.
"""
import hashlib
import json
import re

from .services import RoutingError

PROVIDER_CODES = ("PRINTIFY", "DREAMSHIP", "PRINTWAY")
API_DOCUMENTATION = {
    "PRINTIFY": "https://developers.printify.com/",
    "DREAMSHIP": "https://docs.dreamship.com/reference/createorder",
    "PRINTWAY": (
        "https://printway.io/en/blogs/"
        "notification-of-migration-to-the-new-printway-api-system"
    ),
}
REDAC = "OMITTED_NOT_PRODUCTION_READY"


def _positive_id(value):
    value = str(value or "").strip()
    if not (value.isascii() and value.isdecimal() and len(value) <= 12):
        return None
    number = int(value)
    return number if number > 0 else None


def _stable_dry_run_id(order_reference, provider, items):
    encoded = json.dumps(
        [order_reference, provider, items],
        ensure_ascii=True, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return "DRYRUN-" + hashlib.sha256(encoded).hexdigest()[:20].upper()


def _base_blockers(intent):
    issues = [
        "Thiếu địa chỉ và thông tin giao hàng thực, có xác nhận.",
        "Chưa có file in print-ready và vùng in đã được nhà in chấp thuận.",
        "Chưa kiểm tra đơn nhà in gốc đã hủy/dừng và không sản xuất trùng.",
        "Chưa kiểm định mức độ tương thích vật liệu/kích thước thực tế.",
        "Chưa có cơ chế idempotency và đối soát lỗi API thật.",
        "Live Send bị khóa trong mã nguồn, không thể bật từ giao diện/.env.",
    ]
    if intent["previously_simulated"]:
        issues.append(
            "Đơn demo đã có lịch sử gửi MÔ PHỎNG; không được diễn giải là gửi thật."
        )
    return issues


def _normalized_lines(group):
    """Map canonical item fields into strictly redacted, safe audit rows."""
    result = []
    for item in group["items"]:
        result.append({
            "source_sku": str(item.get("source_sku") or "")[:80],
            "source_variant": str(item.get("source_variant") or "")[:100],
            "quantity": item.get("quantity"),
            "catalog_item_id": str(item.get("catalog_item_id") or "")[:120],
            "provider_variant_id": str(item.get("provider_variant_id") or "")[:120],
            "print_provider_id": str(item.get("print_provider_id") or "")[:30],
            "print_area_key": str(item.get("print_area_key") or "")[:80],
        })
    return result


def _common_line_issues(lines):
    issues = []
    for index, item in enumerate(lines, 1):
        if not item["source_sku"]:
            issues.append(f"Dòng {index}: thiếu SKU nguồn.")
        if not isinstance(item["quantity"], int) or isinstance(item["quantity"], bool) or item["quantity"] < 1:
            issues.append(f"Dòng {index}: số lượng không hợp lệ.")
        if not item["catalog_item_id"] or not item["provider_variant_id"]:
            issues.append(f"Dòng {index}: thiếu catalog hoặc variant nhà in.")
        if not item["print_area_key"]:
            issues.append(f"Dòng {index}: thiếu mã vùng in nhà in.")
    return issues


def _printify_contract(lines, draft_key):
    issues = ["Thiếu Printify Shop ID và lựa chọn shipping_method thực tế."]
    mapped = []
    for i, line in enumerate(lines, 1):
        blueprint_id = _positive_id(line["catalog_item_id"])
        print_provider_id = _positive_id(line["print_provider_id"])
        variant_id = _positive_id(line["provider_variant_id"])
        if not all((blueprint_id, print_provider_id, variant_id)):
            issues.append(
                f"Dòng {i}: Blueprint/Print Provider/Variant ID không hợp lệ. "
                "Mã DEMO không phải mã Printify Catalog."
            )
        mapped.append({
            "blueprint_id": blueprint_id,
            "print_provider_id": print_provider_id,
            "variant_id": variant_id,
            "quantity": line["quantity"],
            "print_areas": {line["print_area_key"]: REDAC}
            if line["print_area_key"] else {},
        })
    return {
        "endpoint_reference": "POST /v1/shops/{shop_id}/orders.json (KHÔNG GỌI)",
        "contract_basis": "Official Printify API Reference — create with blueprint",
        "contract_verified_for_merchant": False,
        "shape_only": {
            "external_id": draft_key,
            "line_items": mapped,
            "shipping_method": None,
            "address_to": REDAC,
        },
        "specific_blockers": issues,
    }


def _dreamship_contract(lines, draft_key):
    # Dreamship's official Create Order docs describe address, line_items,
    # reference_id, test_order. Exact item variant and print_areas must be
    # resolved against the merchant's catalog; don't invent their JSON schema.
    return {
        "endpoint_reference": "POST /v1/orders/ (KHÔNG GỌI)",
        "contract_basis": "Official Dreamship Create Order reference",
        "contract_verified_for_merchant": False,
        "shape_only": {
            "reference_id": draft_key,
            "test_order": True,
            "address": REDAC,
            "line_items": [{
                "quantity": line["quantity"],
                "item_variant": REDAC,
                "print_areas": REDAC,
            } for line in lines],
        },
        "specific_blockers": [
            "Chưa ánh xạ đúng item_variant và print_areas theo tài khoản Dreamship.",
            "test_order=true không thay thế kiểm định payload hoặc cho phép gọi API.",
            "Chưa có shop_key và shipping_method được nhà in xác nhận.",
        ],
    }


def _printway_contract(lines, draft_key):
    # Printway V3 API request schema is not verified in our merchant account.
    # This is intentionally NOT an API-shaped order body.
    return {
        "endpoint_reference": "Printway v3 Order Create — CHƯA XÁC MINH CONTRACT",
        "contract_basis": "Printway v3 migration notice + product read-only probe",
        "contract_verified_for_merchant": False,
        "shape_only": {
            "internal_reference": draft_key,
            "internal_items": [{
                "product_code": line["catalog_item_id"],
                "variant_id": line["provider_variant_id"],
                "quantity": line["quantity"],
                "print_area_key": line["print_area_key"],
                "artwork": REDAC,
            } for line in lines],
            "internal_recipient": REDAC,
        },
        "specific_blockers": [
            "Chưa xác nhận schema tạo đơn Printway v3 từ API Docs tài khoản.",
            "Chưa xác thực nhà máy/kho đáp ứng biến thể và vùng in thật.",
        ],
    }


ADAPTER_BUILDERS = {
    "PRINTIFY": _printify_contract,
    "DREAMSHIP": _dreamship_contract,
    "PRINTWAY": _printway_contract,
}


def build_provider_contract_previews(intent):
    """Return deterministic, blocked preview per provider; absolutely no writes.

    Only a trusted canonical synthetic demo intent may enter. Never accepts
    Shopify staging or real recipient/artwork. Unsupported fields fail closed.
    """
    if not isinstance(intent, dict) or (
        intent.get("schema") != "warmistry.internal.dry_run.v1"
        or intent.get("mode") != "SYNTHETIC_PREVIEW_ONLY"
        or intent.get("provider_order_schema") is not False
        or intent.get("dispatch_authorized") is not False
        or intent.get("has_live_recipient") is not False
        or intent.get("has_artwork_file") is not False
    ):
        raise RoutingError("Sai chế độ hoặc cấu trúc: chỉ nhận intent demo an toàn.")
    reference = intent.get("order_reference")
    if not isinstance(reference, str) or not re.fullmatch(
        r"DEMO-ROUTE-[A-Za-z0-9_-]{1,50}", reference
    ):
        raise RoutingError("Không dùng đơn thật/Shopify trong adapter preview.")
    groups = intent.get("groups")
    if not isinstance(groups, list) or not groups:
        raise RoutingError("Không có nhóm nhà in trong payload demo.")
    found = {}
    for group in groups:
        if not isinstance(group, dict):
            raise RoutingError("Nhóm nhà in không hợp lệ.")
        provider = group.get("provider")
        if provider not in PROVIDER_CODES or provider in found:
            raise RoutingError("Nhà in lạ hoặc nhóm nhà in bị trùng.")
        items = group.get("items")
        if not isinstance(items, list) or not items or not all(
            isinstance(item, dict) for item in items
        ):
            raise RoutingError("Thiếu danh sách dòng sản phẩm hợp lệ.")
        found[provider] = _normalized_lines(group)
    previews = []
    for code in PROVIDER_CODES:
        lines = found.get(code)
        if lines is None:
            previews.append({
                "provider": code, "selected": False,
                "status": "NOT_SELECTED", "send_enabled": False,
                "schema_validated": False, "documentation": API_DOCUMENTATION[code],
                "dry_run_id": None, "line_count": 0, "blockers": [],
                "request_shape": None,
            })
            continue
        key = _stable_dry_run_id(reference, code, lines)
        contract = ADAPTER_BUILDERS[code](lines, key)
        previews.append({
            "provider": code, "selected": True, "status": "BLOCKED_PREVIEW",
            "send_enabled": False,
            "schema_validated": False,
            "documentation": API_DOCUMENTATION[code],
            "dry_run_id": key, "line_count": len(lines),
            "blockers": _base_blockers(intent)
            + _common_line_issues(lines) + contract["specific_blockers"],
            "request_shape": contract["shape_only"],
            "contract_basis": contract["contract_basis"],
            "endpoint_reference": contract["endpoint_reference"],
            "contract_verified_for_merchant": False,
        })
    return {
        "schema": "warmistry.adapter.preview.v1",
        "order_reference": reference,
        "mode": "OFFLINE_SCHEMA_REVIEW_ONLY",
        "all_writes_disabled": True,
        "dispatch_authorized": False,
        "provider_count": len(found),
        "providers": previews,
        "message": (
            "Đây là các khung schema mô phỏng, không phải đơn gửi được. "
            "Không sử dụng kết quả để tự động gửi xưởng."
        ),
    }
