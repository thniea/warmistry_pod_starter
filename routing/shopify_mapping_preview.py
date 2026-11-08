"""Provider routing preview for any Shopify Staging order.

Matches Teeinblue fulfilled SKU + exact purchased Shopify variant title to a
staff-verified catalog mapping for the chosen destination provider.

No guessing from marketing collections or product titles.
No real provider, Shopify or email writes; no customer contact details.
"""
from datetime import timedelta
from django.utils import timezone

from .models import ProviderManualVerification, ProviderProductMapping
from shopify_staging.models import ShopifyFulfillmentSnapshot


def preview_staged_order(order):
    snapshot = ShopifyFulfillmentSnapshot.objects.filter(order_id=order.pk).first()
    blockers = []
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
    lines = []
    for line in order.lines.all().order_by("pk"):
        issues = list(blockers)
        latest = line.manual_verifications.select_related("verified_by").first()
        selected = latest.requested_provider if latest else ""
        original = latest.original_provider if latest else ""
        matched = None
        candidate = None
        if not latest:
            issues.append("Chưa có xác minh nhà in gốc của nhân viên.")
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
            issues.append("Chưa chọn nhà in muốn chuyển.")
        elif line.fulfilled_sku and line.variant_title:
            mapping_qs = ProviderProductMapping.objects.filter(
                source_sku=line.fulfilled_sku.strip(),
                source_variant=line.variant_title.strip(),
                provider__code=selected,
                is_active=True,
            ).select_related("provider")
            candidate = mapping_qs.first()
            if not candidate:
                issues.append(
                    "Chưa có ánh xạ đúng SKU + biến thể + nhà in đích."
                )
            elif not candidate.is_verified:
                issues.append(
                    "Có mapping nhưng chưa được xác minh tương thích kỹ thuật."
                )
            elif not all((
                candidate.catalog_item_id.strip(),
                candidate.variant_id.strip(),
                candidate.print_area_key.strip(),
            )):
                issues.append("Mapping thiếu mã catalog, biến thể hoặc vùng in.")
            elif selected == "PRINTIFY" and not (
                candidate.print_provider_id.isdecimal()
                and int(candidate.print_provider_id) > 0
            ):
                issues.append(
                    "Mapping Printify thiếu Print Provider ID: "
                    "cùng Blueprint có thể do nhiều xưởng khác nhau sản xuất."
                )
            else:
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
            "manual": latest,
            "mapping": matched,
            "candidate": candidate,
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
