"""Provider routing preview for any Shopify Staging order.

Matches Teeinblue fulfilled SKU + exact purchased Shopify variant title to a
staff-verified catalog mapping for the chosen destination provider.

No guessing from marketing collections or product titles.
No real provider, Shopify or email writes; no customer contact details.
"""
from datetime import timedelta
from django.utils import timezone

from .models import (
    ProviderManualVerification, ProviderProductMapping, StagingRoutingPlan,
    TeeinblueProviderAssignment,
)
from .mapping_matrix import PROVIDER_CODES, _mapping_status
from shopify_staging.models import ShopifyFulfillmentSnapshot


def preview_staged_order(order):
    snapshot = ShopifyFulfillmentSnapshot.objects.filter(order_id=order.pk).first()
    blockers = []
    if order.fulfillment_status in ("FULFILLED", "PARTIALLY_FULFILLED"):
        blockers.append(
            "Shopify Staging đã ghi nhận Fulfilled/Partially Fulfilled; "
            "không đổi nhà in dù chưa có snapshot mới."
        )
    if snapshot is None:
        blockers.append("Chưa có snapshot Shopify mới nhất.")
    else:
        if snapshot.checked_at < timezone.now() - timedelta(minutes=30):
            blockers.append("Snapshot Shopify đã cũ quá 30 phút.")
        if snapshot.financial_status != "PAID":
            blockers.append("Trạng thái thanh toán Shopify chưa phải PAID.")
        if snapshot.fulfillment_status != "UNFULFILLED":
            blockers.append("Đơn không ở trạng thái UNFULFILLED tại Shopify.")
        if snapshot.fulfillment_count or snapshot.tracking_count:
            blockers.append("Shopify đã có Fulfillment hoặc tracking.")
        if snapshot.fulfillment_order_access == "PAGINATION_INCOMPLETE":
            blockers.append("Thông tin Fulfillment Orders chưa đọc hết trang.")
        elif snapshot.fulfillment_order_access != "ACCESSIBLE_PARTIAL_SCOPE":
            blockers.append(
                "Chưa đọc được Fulfillment Orders Shopify; "
                "không suy ra nhà in gốc chưa nhận đơn."
            )
    lines = []
    for line in order.lines.all().order_by("pk"):
        issues = list(blockers)
        latest = line.manual_verifications.select_related("verified_by").first()
        assignment = TeeinblueProviderAssignment.objects.filter(line=line).first()
        draft = StagingRoutingPlan.objects.filter(line=line).first()
        original = (
            assignment.assigned_provider if assignment
            else latest.original_provider if latest else ""
        )
        draft_current = bool(
            assignment and draft
            and draft.assignment_version == assignment.version
            and draft.original_provider == assignment.assigned_provider
            and draft.status == StagingRoutingPlan.DRAFT
        )
        selected = (
            draft.selected_provider if draft_current
            else original if assignment
            else latest.requested_provider if latest else ""
        )
        mode = (
            draft.routing_mode if draft_current else
            StagingRoutingPlan.ORIGINAL if assignment else "UNASSIGNED"
        )
        matched = None
        candidate = None
        # Expose already-saved mappings even when they are inactive or the
        # operator has not selected a destination yet; never imply "missing".
        by_provider = {}
        if line.fulfilled_sku and line.variant_title:
            for record in ProviderProductMapping.objects.filter(
                source_sku=line.fulfilled_sku.strip(),
                source_variant=line.variant_title.strip(),
                provider__code__in=PROVIDER_CODES,
            ).select_related("provider"):
                by_provider[record.provider.code] = record
        provider_options = []
        for code in PROVIDER_CODES:
            record = by_provider.get(code)
            state, label, reviewed = _mapping_status(record, code)
            provider_options.append({
                "code": code, "mapping": record, "status": state,
                "label": label, "reviewed": reviewed,
            })
        if not assignment:
            issues.append("Chưa có bản ghi nhà in Product Base Teeinblue theo từng dòng.")
        elif assignment.source_method != TeeinblueProviderAssignment.TEEINBLUE_API:
            issues.append("Nhà in Product Base mới được nhân viên xác nhận, chưa xác minh API.")
        if draft and not draft_current:
            issues.append("Lựa chọn nhà in nháp đã cũ; cần chọn lại.")
        if not latest:
            issues.append("Chưa có nhật ký xác minh trạng thái đã gửi/chưa gửi ở xưởng gốc.")
        elif latest.source_state not in (
            ProviderManualVerification.NOT_SENT,
            ProviderManualVerification.CANCELLED,
        ):
            issues.append("Nhà in gốc chưa được xác nhận an toàn để đổi.")
        elif not snapshot or latest.snapshot_checked_at != snapshot.checked_at:
            issues.append("Nhật ký xác minh không khớp với snapshot Shopify hiện tại.")
        if not line.fulfilled_sku:
            issues.append("Thiếu SKU Teeinblue trong Shopify line properties.")
        if not line.variant_title:
            issues.append(
                "Thiếu tiêu đề biến thể Shopify. Cần đồng bộ lại để xác minh "
                "chất liệu/kích thước, không suy đoán theo tên sản phẩm."
            )
        if not line.design_url:
            issues.append("Thiếu link file thiết kế Teeinblue.")
        if not selected:
            issues.append("Chưa có nhà in đích. Mặc định là nhà in đã gắn trong Teeinblue.")
        elif line.fulfilled_sku and line.variant_title:
            candidate = by_provider.get(selected)
            state, _, reviewed = _mapping_status(candidate, selected)
            if candidate is None:
                issues.append("Chưa có ánh xạ đúng SKU + biến thể + nhà in đích.")
            elif state == "INACTIVE":
                issues.append("Mapping nhà in đích đang không hoạt động.")
            elif state == "PROVIDER_INACTIVE":
                issues.append("Nhà in đích đang tạm ngừng hoạt động.")
            elif state == "REVIEW":
                issues.append("Có mapping nhưng chưa được xác minh tương thích kỹ thuật.")
            elif state == "INCOMPLETE":
                issues.append("Mapping thiếu mã catalog, biến thể, vùng in hoặc Print Provider ID.")
            elif reviewed:
                matched = candidate
        # A Teeinblue design URL can be a preview, not necessarily print-ready.
        issues.append(
            "Chưa kiểm định file thiết kế đạt chuẩn in của nhà in đích."
        )
        # Even a verified mapping and fresh staff check never authorizes send:
        # production adapter, cancellation and reliable idempotency remain off.
        lines.append({
            "line": line,
            "original": original,
            "target": selected,
            "routing_mode": mode,
            "source_method": assignment.source_method if assignment else "",
            "source_assignment_confirmed": bool(assignment),
            "manual": latest,
            "mapping": matched,
            "candidate": candidate,
            "provider_options": provider_options,
            "issues": issues,
        })

    return {
        "order": order,
        "snapshot": snapshot,
        "lines": lines,
        "can_send": False,
        "message": (
            "CHỈ XEM TRƯỚC. Không tạo đơn tại Printify/Dreamship/Printway, "
            "không tạo tracking và không gửi email."
        ),
    }
