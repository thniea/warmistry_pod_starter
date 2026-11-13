"""Local artwork reference inspection and per-line routing comparison.

This is a READ-ONLY decision-support view, not a print-ready validator.
A URL in Shopify is neither fetched nor proof of resolution, size, DPI,
color profile, transparent background, licensing, or printer approval.
No customer/artwork URLs are returned to the rendered template.
"""
import ipaddress
from urllib.parse import urlsplit

from shopify_staging.models import ShopifyLineStaging
from .audit import LABELS, classify_staging_order
from .mapping_matrix import PROVIDER_CODES
from .mapping_quality import assess_mapping
from .models import ProviderProductMapping, TeeinblueProviderAssignment, StagingRoutingPlan
from .teeinblue_artwork_sync import stored_artwork_report


ARTWORK_STATES = {
    "MISSING": "Chưa có link thiết kế",
    "PREVIEW_ONLY": "Chỉ có ảnh xem trước, chưa có file in",
    "INVALID_REFERENCE": "Link file in chưa đạt kiểm tra URL cơ bản",
    "REFERENCE_ONLY": "Đã ghi nhận link, chưa kiểm định file in",
}


def inspect_artwork_reference(line):
    """Validate only a reference's scheme/structure; never fetch the file."""
    value = (line.design_url or "").strip()
    if not value:
        state = "PREVIEW_ONLY" if line.customization_image_url else "MISSING"
    else:
        try:
            parsed = urlsplit(value)
            hostname = parsed.hostname or ""
            invalid = (
                parsed.scheme.lower() != "https"
                or not hostname
                or parsed.username is not None
                or parsed.password is not None
                or any(ord(ch) < 33 for ch in value)
                or hostname.lower() == "localhost"
                or hostname.lower().endswith((".localhost", ".local", ".internal"))
            )
            try:
                ip = ipaddress.ip_address(hostname)
            except ValueError:
                pass
            else:
                invalid = invalid or not ip.is_global
            state = "INVALID_REFERENCE" if invalid else "REFERENCE_ONLY"
        except ValueError:
            state = "INVALID_REFERENCE"
    return {
        "status": state,
        "label": ARTWORK_STATES[state],
        "link_recorded": bool(value),
        "content_downloaded": False,
        "file_inspected": False,
        "print_ready": False,
        "checks_missing": [
            "Chưa kiểm tra định dạng file thực, độ phân giải, DPI và kích thước.",
            "Chưa kiểm tra vùng in, bleed, color profile và yêu cầu của nhà in.",
            "Chưa xác minh nội dung artwork là print-ready từ Teeinblue.",
        ],
    }


def build_artwork_routing_review(order):
    """Inspect one Shopify Staging order; no writes, API calls, artwork downloads."""
    snapshot = getattr(order, "fulfillment_snapshot", None)
    state = classify_staging_order(order, snapshot)
    lines = list(
        ShopifyLineStaging.objects.filter(order=order)
        .prefetch_related("manual_verifications").order_by("pk")
    )
    skus = {line.fulfilled_sku.strip() for line in lines if line.fulfilled_sku.strip()}
    variants = {line.variant_title.strip() for line in lines if line.variant_title.strip()}
    by_key = {}
    if skus and variants:
        for mapping in ProviderProductMapping.objects.filter(
            source_sku__in=skus,
            source_variant__in=variants,
            provider__code__in=PROVIDER_CODES,
        ).select_related("provider"):
            by_key[(
                mapping.source_sku.strip(), mapping.source_variant.strip(),
                mapping.provider.code,
            )] = mapping
    review_rows = []
    for line in lines:
        sku = line.fulfilled_sku.strip()
        variant = line.variant_title.strip()
        evidence = list(line.manual_verifications.all())
        latest = evidence[0] if evidence else None
        assigned = TeeinblueProviderAssignment.objects.filter(line=line).first()
        plan = StagingRoutingPlan.objects.filter(line=line).first()
        source_provider = assigned.assigned_provider if assigned else (
            latest.original_provider if latest else ""
        )
        plan_valid = bool(
            assigned and plan and plan.status == StagingRoutingPlan.DRAFT
            and plan.assignment_version == assigned.version
            and plan.original_provider == assigned.assigned_provider
        )
        chosen_provider = plan.selected_provider if plan_valid else source_provider
        chosen_mode = plan.routing_mode if plan_valid else (
            "ORIGINAL" if assigned else "UNASSIGNED"
        )
        artwork = inspect_artwork_reference(line)
        provider_choices = []
        for code in PROVIDER_CODES:
            record = by_key.get((sku, variant, code)) if sku and variant else None
            result = assess_mapping(record, code)
            issues = list(result["issues"])
            if source_provider == code:
                issues.append(
                    "Đây là nhà in gốc: có thể giữ nguyên, nhưng không tính là một nhà in thay thế."
                )
            provider_choices.append({
                "code": code,
                "mapping_id": record.pk if record else None,
                "status": result["status"],
                "label": result["label"],
                "issues": issues,
                "local_fields_complete": result["status"] == "LOCAL_COMPLETE",
                "eligible_for_send": False,
            })
        local_candidates = [
            option["code"] for option in provider_choices
            if option["local_fields_complete"]
            and option["code"] != source_provider
        ]
        original_local_complete = next(
            (option["local_fields_complete"] for option in provider_choices
             if option["code"] == source_provider), False
        )
        blockers = []
        if state in ("FULFILLED", "FULFILLED_STAGING"):
            blockers.append("Shopify có tín hiệu Fulfilled/tracking: chặn đổi nhà in.")
        elif state != "STAFF_REVIEW":
            blockers.append("Cần đối chiếu lại trạng thái Shopify và Fulfillment Orders.")
        if not sku:
            blockers.append("Thiếu SKU Teeinblue.")
        if not variant:
            blockers.append("Thiếu biến thể tại thời điểm mua.")
        if artwork["status"] != "REFERENCE_ONLY":
            blockers.append(artwork["label"] + ".")
        blockers.append(
            "File thiết kế chưa được kiểm định thực tế; link không phải bằng chứng print-ready."
        )
        if assigned is None:
            blockers.append("Chưa có bản ghi xác nhận nhà in Product Base Teeinblue.")
        if latest is None:
            blockers.append("Chưa có nhật ký nhân viên về tình trạng nhà in gốc.")
        else:
            blockers.append(
                "Nhật ký nhân viên không thay thế xác minh độc lập việc hủy/dừng đơn ở nhà in gốc."
            )
        if chosen_mode == "OVERRIDE" and not local_candidates:
            blockers.append("Chưa có nhà in thay thế với đủ trường mapping nội bộ.")
        if chosen_mode == "ORIGINAL" and not original_local_complete:
            blockers.append("Mapping nhà in gốc chưa đủ trường nội bộ để đối chiếu.")
        blockers.append("Chưa có cơ chế gửi thật, kiểm soát trùng và xác nhận nhà in.")
        review_rows.append({
            "pk": line.pk, "product_title": line.product_title,
            "sku": sku, "variant": variant,
            "quantity": line.quantity,
            "artwork": artwork, "providers": provider_choices,
            "latest_source": source_provider,
            "latest_target": chosen_provider,
            "routing_mode": chosen_mode,
            "source_method": assigned.source_method if assigned else "",
            "default_locally_complete": original_local_complete,
            "local_candidates": local_candidates,
            "candidate_count": len(local_candidates),
            "blockers": blockers,
            "dispatch_allowed": False,
            "recommendation": (
                "Không đề xuất chuyển xưởng: trạng thái Shopify đã Fulfilled."
                if state in ("FULFILLED", "FULFILLED_STAGING")
                else (
                    "Ưu tiên giữ nhà in Teeinblue đã gắn; có thể đổi thủ công nếu đủ điều kiện."
                    if assigned else
                    "Chưa xác minh nhà in được Teeinblue gắn; cần đối chiếu Product Base."
                )
            ),
        })
    return {
        "order": order,
        "teeinblue_artwork": stored_artwork_report(order),
        "state": state, "state_label": LABELS[state],
        "lines": review_rows,
        "line_count": len(review_rows),
        "links_recorded": sum(r["artwork"]["link_recorded"] for r in review_rows),
        "references_needing_validation": sum(
            not r["artwork"]["print_ready"] for r in review_rows
        ),
        "dispatch_allowed": False,
        "automatic_provider_selection": False,
        "message": (
            "CHỈ ĐÁNH GIÁ DỮ LIỆU. Không tải file thiết kế, không cấp quyền gửi, "
            "không tự chọn nhà in hoặc cập nhật Shopify."
        ),
    }
