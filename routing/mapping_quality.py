"""Read-only catalog and local mapping quality checks. Never authorizes dispatch."""
import re
from collections import Counter
from .mapping_matrix import PROVIDER_CODES, build_mapping_matrix
from .provider_api import ProviderProbeError

def _positive_decimal(value):
    value = str(value or "").strip()
    return bool(value and value.isascii() and value.isdecimal()
                and len(value) <= 12 and int(value) > 0)

def assess_mapping(mapping, code):
    """Return independent quality warnings; no DB or provider writes."""
    if mapping is None:
        return {
            "code": code, "status": "MISSING", "label": "Chưa cấu hình",
            "issues": ["Chưa có mapping đúng SKU + biến thể + nhà in."],
            "mapping": None, "can_send": False,
        }
    issues = []
    if not mapping.is_active:
        issues.append("Mapping đang không hoạt động.")
    if not mapping.provider.active:
        issues.append("Nhà in đích đang tạm ngừng hoạt động.")
    if not mapping.is_verified:
        issues.append("Chưa đánh dấu xác minh tương thích.")
    if not mapping.catalog_item_id.strip():
        issues.append("Thiếu mã sản phẩm/catalog tại nhà in.")
    if not mapping.variant_id.strip():
        issues.append("Thiếu Variant ID tại nhà in.")
    if not mapping.print_area_key.strip():
        issues.append("Thiếu mã vùng in tại nhà in.")
    if code == "PRINTIFY":
        if mapping.catalog_item_id and not _positive_decimal(mapping.catalog_item_id):
            issues.append("Printify Blueprint ID không phải số nguyên dương.")
        if mapping.variant_id and not _positive_decimal(mapping.variant_id):
            issues.append("Printify Variant ID không phải số nguyên dương.")
        if not _positive_decimal(mapping.print_provider_id):
            issues.append("Thiếu hoặc sai Printify Print Provider ID.")
    elif code == "PRINTWAY" and mapping.catalog_item_id.strip():
        if not re.fullmatch(r"[A-Za-z0-9_-]{2,32}", mapping.catalog_item_id.strip()):
            issues.append("Printway Product Code không hợp lệ.")
    status, label = (
        ("REVIEW", "Cần hoàn thiện") if issues
        else ("LOCAL_COMPLETE", "Đủ trường nội bộ, chưa duyệt sản xuất")
    )
    return {
        "code": code, "status": status, "label": label,
        "issues": issues, "mapping": mapping, "can_send": False,
    }

def build_mapping_quality(max_lines=500, matrix=None):
    """Build cross-provider coverage across exact source SKU + variant."""
    if matrix is None:
        matrix = build_mapping_matrix(max_lines=max_lines)
    totals = Counter()
    rows = []
    for row in matrix["rows"]:
        options = []
        for option in row["providers"]:
            review = assess_mapping(option["mapping"], option["code"])
            totals[review["status"]] += 1
            options.append(review)
        rows.append({
            "sku": row["sku"], "variant": row["variant"],
            "order_count": row["order_count"], "providers": options,
        })
    return {
        "rows": rows, "combinations": matrix["distinct_combinations"],
        "total_cells": sum(totals.values()),
        "configured": totals["REVIEW"] + totals["LOCAL_COMPLETE"],
        "missing": totals["MISSING"], "needs_review": totals["REVIEW"],
        "local_complete": totals["LOCAL_COMPLETE"], "can_send": False,
    }

def inspect_mapping_catalog_readonly(mapping):
    """Opt-in catalog read for a single mapping; no DB mutations.

    Printify uses GET; Printway POST /products/detail is a catalog read.
    Neither proves physical equivalence, print file validity or shipping.
    """
    code = mapping.provider.code
    local = assess_mapping(mapping, code)
    if code == "PRINTIFY":
        if not all(_positive_decimal(v) for v in (
            mapping.catalog_item_id, mapping.print_provider_id,
            mapping.variant_id,
        )):
            raise ProviderProbeError("Thiếu Blueprint/Provider/Variant ID hợp lệ; chưa gọi API.")
        from .printify_readiness import inspect_printify_variant_readiness
        data = inspect_printify_variant_readiness(
            mapping.catalog_item_id, mapping.print_provider_id, mapping.variant_id
        )
        return {
            "provider": code,
            "status": "CATALOG_US_LISTED" if data["us_shipping_listed"] else "CATALOG_US_UNCONFIRMED",
            "product": data["blueprint_title"],
            "provider_title": data["provider_title"],
            "variant": data["variant_title"],
            "us_shipping_listed": data["us_shipping_listed"],
            "size_measurements": data["size_guide_measurements"],
            "print_areas": [],
            "local_issues": local["issues"],
            "notes": [
                "Catalog match không chứng minh chất liệu/kích thước thực tế tương thích.",
                "Chưa xác minh vùng in Printify hoặc file print-ready.",
                "Chưa xác minh nhà in gốc hoặc khả năng gửi lại đơn.",
            ],
            "can_send": False,
        }
    if code == "PRINTWAY":
        if not re.fullmatch(r"[A-Za-z0-9_-]{2,32}", mapping.catalog_item_id.strip()):
            raise ProviderProbeError("Printway Product Code không hợp lệ; chưa gọi API.")
        if not mapping.variant_id.strip():
            raise ProviderProbeError("Thiếu Printway Variant ID; chưa gọi API.")
        from .printway_product_detail import inspect_printway_product
        data = inspect_printway_product(mapping.catalog_item_id.strip())
        variant = next((
            v for v in data["variants"]
            if v["variant_id"] == mapping.variant_id.strip()
        ), None)
        if variant is None:
            raise ProviderProbeError(
                "Không tìm thấy Variant trong dữ liệu catalog đọc được; chưa thể xác minh."
            )
        areas = sorted({
            a["key"] for loc in variant["locations"]
            for a in loc["areas"] if a["key"]
        })
        area_found = bool(mapping.print_area_key.strip()
                          and mapping.print_area_key.strip() in areas)
        return {
            "provider": code,
            "status": "CATALOG_VARIANT_AREA_LISTED" if area_found else "CATALOG_AREA_UNCONFIRMED",
            "product": data["name"], "provider_title": "Printway",
            "variant": variant["variant_title"],
            "us_shipping_listed": None, "size_measurements": [],
            "print_areas": areas, "local_issues": local["issues"],
            "notes": [
                "Catalog match không chứng minh chất liệu/kích thước thực tế tương thích.",
                "Print area catalog không chứng minh file thiết kế in được.",
                "Chưa đối chiếu shipping US hoặc trạng thái nhà in gốc.",
            ],
            "can_send": False,
        }
    raise ProviderProbeError(
        "Chưa có API đối chiếu Dreamship Variant đã xác minh; yêu cầu kiểm tra thủ công."
    )
