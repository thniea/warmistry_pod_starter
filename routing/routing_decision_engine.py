"""Fail-closed operator decision matrix across Shopify, mapping and artwork.

A technical pixel PASS never authorizes real production. Recommendation is a
*review priority*, not selection or API dispatch.
"""
from .audit import classify_staging_order
from .mapping_quality import assess_mapping
from .models import ProviderProductMapping
from .mapping_matrix import PROVIDER_CODES


def build_operator_decision(line, provider_code, artwork_report=None):
    if provider_code not in PROVIDER_CODES:
        raise ValueError("Nhà in không hợp lệ.")
    order = line.order
    state = classify_staging_order(
        order, getattr(order, "fulfillment_snapshot", None)
    )
    mapping = ProviderProductMapping.objects.filter(
        source_sku=line.fulfilled_sku.strip(),
        source_variant=line.variant_title.strip(),
        provider__code=provider_code,
    ).select_related("provider").first()
    local = assess_mapping(mapping, provider_code)
    original = line.manual_verifications.order_by(
        "-verified_at", "-pk"
    ).first()
    issues = []
    if state in ("FULFILLED", "FULFILLED_STAGING"):
        issues.append("Đơn có tín hiệu đã Fulfilled/tracking; KHÔNG chuyển xưởng.")
    else:
        issues.append(
            "Chưa có xác nhận độc lập rằng Teeinblue và nhà in gốc đã dừng/hủy."
        )
    if state != "STAFF_REVIEW":
        issues.append("Snapshot/FO không đủ hoặc không còn mới để đối soát.")
    if not line.fulfilled_sku.strip() or not line.variant_title.strip():
        issues.append("Thiếu SKU hoặc biến thể nguồn đã mua.")
    if original is None:
        issues.append("Chưa ghi nhận đối chiếu nhà in gốc.")
    elif original.original_provider == provider_code:
        issues.append("Không thể đổi nhà in sang chính nhà in gốc.")
    elif original.source_state not in ("NOT_SENT", "CANCELLED_CONFIRMED"):
        issues.append("Nhà in gốc chưa được nhân viên ghi nhận ở trạng thái dừng/hủy.")
    issues.extend(local["issues"])
    if artwork_report is None:
        issues.append("Chưa kiểm tra file thực tế đã tải lên.")
    elif artwork_report["basic_pixel_check"] != "PASS_BASIC":
        issues.append("File chưa vượt qua kiểm tra pixel/DPI cơ bản hoặc cần xem PDF.")
    issues.extend([
        "Chưa xác minh spec sản xuất, vùng in và chất liệu thực tế của nhà in.",
        "Chưa xác minh địa chỉ/vận chuyển, phí và file print-ready.",
        "Live Send đang khóa; chưa triển khai idempotency và đối soát timeout API.",
    ])
    priority = (
        "DO_NOT_SWITCH" if state in ("FULFILLED", "FULFILLED_STAGING")
        else "MANUAL_REVIEW_ONLY"
    )
    return {
        "provider": provider_code,
        "shopify_state": state,
        "mapping_status": local["status"],
        "mapping_label": local["label"],
        "artwork_status": artwork_report["basic_pixel_check"] if artwork_report else "NOT_TESTED",
        "priority": priority,
        "issues": issues,
        "issue_count": len(issues),
        "send_allowed": False,
        "automatic_selection": False,
        "label": (
            "Không chuyển xưởng" if priority == "DO_NOT_SWITCH"
            else "Chỉ đối chiếu thủ công; chưa cho phép gửi"
        ),
    }


def build_all_provider_decisions(line, artwork_report=None):
    return [
        build_operator_decision(line, code, artwork_report)
        for code in PROVIDER_CODES
    ]
