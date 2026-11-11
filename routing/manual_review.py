"""Staff verification of origin provider before any real order dispatch.

A signed human note is not independent proof, and NEVER enables an external
API send. We save each signed record append-only for audit and supervisor review.
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import ProviderManualVerification
from shopify_staging.models import ShopifyFulfillmentSnapshot


class ProviderManualReviewError(Exception):
    pass


@transaction.atomic
def record_verification(
    *, line, original_provider, requested_provider, source_state,
    evidence_reference, reviewer, explicit_confirmation,
):
    if not reviewer or not reviewer.is_staff or not reviewer.is_active:
        raise ProviderManualReviewError("Cần đăng nhập bằng tài khoản nhân viên.")
    if not explicit_confirmation:
        raise ProviderManualReviewError("Nhân viên cần tích xác nhận đã đối chiếu nguồn.")
    allowed_provider = {"PRINTIFY", "DREAMSHIP", "PRINTWAY"}
    if original_provider not in allowed_provider or requested_provider not in allowed_provider:
        raise ProviderManualReviewError("Nhà in gốc và nhà in thay thế không hợp lệ.")
    # ORIGINAL mode may intentionally keep the Teeinblue-assigned provider.
    # Equal source/destination is no longer an error: only an explicit
    # OVERRIDE routing draft must target a different provider.
    states = {value for value, _ in ProviderManualVerification.SOURCE_STATE_CHOICES}
    if source_state not in states:
        raise ProviderManualReviewError("Trạng thái nhà in gốc không hợp lệ.")
    note = (evidence_reference or "").strip()
    if not 10 <= len(note) <= 250:
        raise ProviderManualReviewError(
            "Mô tả nguồn kiểm tra từ 10–250 ký tự, không nhập thông tin khách."
        )
    order = line.order
    if not order.shopify_order_gid:
        raise ProviderManualReviewError("Thiếu Shopify GID.")
    # Read directly from DB: do not trust a cached OneToOne relation after refresh.
    snapshot = ShopifyFulfillmentSnapshot.objects.filter(order_id=order.pk).first()
    safe_state = source_state in {
        ProviderManualVerification.NOT_SENT,
        ProviderManualVerification.CANCELLED,
    }
    if safe_state:
        if order.fulfillment_status in ("FULFILLED", "PARTIALLY_FULFILLED"):
            raise ProviderManualReviewError(
                "Shopify Staging ghi nhận đơn đã Fulfilled/Partially Fulfilled; "
                "không xác nhận trạng thái an toàn để đổi nhà in."
            )
        if snapshot is None:
            raise ProviderManualReviewError(
                "Chưa có snapshot Shopify; chạy inspect_shopify_fulfillment --save."
            )
        if snapshot.checked_at < timezone.now() - timedelta(minutes=30):
            raise ProviderManualReviewError(
                "Snapshot Shopify đã quá 30 phút. Cần đọc lại trạng thái trước khi xác minh."
            )
        if snapshot.financial_status != "PAID":
            raise ProviderManualReviewError("Shopify chưa xác nhận PAID.")
        if snapshot.fulfillment_status not in {"UNFULFILLED", "NOT_FULFILLED"}:
            raise ProviderManualReviewError(
                "Shopify đã Fulfilled hoặc trạng thái chưa an toàn; không ghi nhận 'chưa gửi/đã hủy'."
            )
        if snapshot.fulfillment_count > 0 or snapshot.tracking_count > 0:
            raise ProviderManualReviewError(
                "Shopify đã có Fulfillment/tracking; cần xử lý ngoại lệ."
            )
        if source_state == ProviderManualVerification.NOT_SENT:
            unsafe_requests = {
                "SUBMITTED", "ACCEPTED", "CANCELLATION_REQUESTED",
                "CANCELLATION_REJECTED",
            }
            if any(
                x.get("request_status") in unsafe_requests
                for x in snapshot.fulfillment_orders if isinstance(x, dict)
            ):
                raise ProviderManualReviewError(
                    "Shopify ghi nhận yêu cầu Fulfillment đã gửi/được chấp nhận. "
                    "Không thể xác nhận 'chưa gửi' nếu chưa xử lý nguồn."
                )

    return ProviderManualVerification.objects.create(
        line=line,
        original_provider=original_provider,
        requested_provider=requested_provider,
        source_state=source_state,
        evidence_reference=note,
        verified_by=reviewer,
        snapshot_checked_at=snapshot.checked_at if snapshot else None,
    )
