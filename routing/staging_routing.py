"""Staff-reviewed Teeinblue source and default/override routing drafts.

This service NEVER issues production orders. It creates metadata-only plans
that stay DRAFT even if mappings are locally complete. The assigned printer
must come from a confirmed Teeinblue Product Base observation, not a
marketing title, SKU guess, or an arbitrary product mapping is_default flag.
"""
import re

from django.db import transaction
from .audit import classify_staging_order
from .mapping_quality import assess_mapping
from .models import (
    ProviderProductMapping, StagingRoutingEvent, StagingRoutingPlan,
    TeeinblueProviderAssignment,
)
from .mapping_matrix import PROVIDER_CODES
from shopify_staging.models import ShopifyLineStaging


class StagingRoutingError(ValueError):
    pass


def _require_staff(actor):
    if actor is None or not actor.is_active or not actor.is_staff:
        raise StagingRoutingError("Chỉ nhân viên đã đăng nhập được lưu lựa chọn điều phối.")


def _guard_live_line(line):
    from .models import PrintifyPilotSubmission
    if PrintifyPilotSubmission.objects.filter(intent__line=line).exclude(
        state__in=(PrintifyPilotSubmission.PREPARED, PrintifyPilotSubmission.APPROVED)
    ).exists():
        raise StagingRoutingError("Đã có lần Create Printify; khóa sửa tuyến để tránh gửi trùng. Cần đối soát.")


def _validate_reference(value):
    ref = (value or "").strip()
    # Deliberately only opaque product-base evidence reference, not a URL,
    # customer details, email or product artwork link.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{5,119}", ref):
        raise StagingRoutingError(
            "Mã tham chiếu Product Base phải dài 6–120 ký tự, "
            "không nhập URL, thông tin khách hoặc file thiết kế."
        )
    if "://" in ref or "@" in ref:
        raise StagingRoutingError("Không lưu URL, token hoặc dữ liệu khách trong mã tham chiếu.")
    return ref


@transaction.atomic
def record_teeinblue_assigned_provider(
    *, line_id, provider_code, source_reference, actor, confirmed,
):
    """Record an operator's *observed* Product Base default printer.

    Teeinblue API is not yet verified as a source of provider assignment.
    A staff note is not re-labelled as API sourced. Changing the assignment
    invalidates any prior draft to prevent stale original/selected pairs.
    """
    _require_staff(actor)
    if confirmed is not True:
        raise StagingRoutingError("Cần xác nhận đã trực tiếp kiểm tra Product Base.")
    if provider_code not in PROVIDER_CODES:
        raise StagingRoutingError("Nhà in gốc không hợp lệ.")
    reference = _validate_reference(source_reference)
    line = ShopifyLineStaging.objects.select_for_update().get(pk=line_id)
    _guard_live_line(line)
    if not line.order.shopify_order_gid:
        raise StagingRoutingError("Thiếu Shopify Order GID.")
    existing = TeeinblueProviderAssignment.objects.select_for_update().filter(
        line=line
    ).first()
    if existing is not None and (
        existing.assigned_provider == provider_code
        and existing.source_reference == reference
        and existing.source_method == TeeinblueProviderAssignment.STAFF_PRODUCT_BASE
    ):
        return existing, False
    if existing is None:
        record = TeeinblueProviderAssignment.objects.create(
            line=line, assigned_provider=provider_code,
            source_method=TeeinblueProviderAssignment.STAFF_PRODUCT_BASE,
            source_reference=reference, version=1, recorded_by=actor,
        )
    else:
        existing.version += 1
        existing.assigned_provider = provider_code
        existing.source_method = TeeinblueProviderAssignment.STAFF_PRODUCT_BASE
        existing.source_reference = reference
        existing.recorded_by = actor
        existing.save()
        record = existing
        # Freeze prior plan even if the selected printer happens to be unchanged.
        StagingRoutingPlan.objects.filter(line=line).update(
            status=StagingRoutingPlan.STALE
        )
    StagingRoutingEvent.objects.create(
        line=line, actor=actor,
        event_type="PRODUCT_BASE_SOURCE_RECORDED",
        original_provider=provider_code,
        description=(
            "Nhân viên ghi nhận xưởng Product Base; không phải xác minh API. "
            f"Phiên bản nguồn #{record.version}."
        ),
    )
    return record, True


@transaction.atomic
def save_staging_routing_draft(
    *, line_id, mode, selected_provider, reason, actor, confirmed,
):
    """Save a non-sendable draft for default printer or explicit override."""
    _require_staff(actor)
    if confirmed is not True:
        raise StagingRoutingError("Nhân viên phải xác nhận lựa chọn trước khi lưu.")
    line = ShopifyLineStaging.objects.select_for_update().select_related("order").get(pk=line_id)
    _guard_live_line(line)
    source = TeeinblueProviderAssignment.objects.select_for_update().filter(line=line).first()
    if source is None:
        raise StagingRoutingError(
            "Chưa có nhà in mặc định đối chiếu từ Teeinblue Product Base. "
            "Hãy xác nhận nguồn trước khi lựa chọn."
        )
    if mode not in (StagingRoutingPlan.ORIGINAL, StagingRoutingPlan.OVERRIDE):
        raise StagingRoutingError("Chế độ điều phối không hợp lệ.")
    state = classify_staging_order(
        line.order, getattr(line.order, "fulfillment_snapshot", None)
    )
    if state in ("FULFILLED", "FULFILLED_STAGING"):
        raise StagingRoutingError(
            "Đơn đã có bằng chứng Fulfilled/tracking. Không lưu lựa chọn gửi lại."
        )
    original = source.assigned_provider
    if mode == StagingRoutingPlan.ORIGINAL:
        # An old OVERRIDE selection left in the browser must never change
        # the default destination; ORIGINAL always means the source provider.
        chosen = original
        comment = "Giữ nhà in đã gắn trong Product Base."
    else:
        if selected_provider not in PROVIDER_CODES:
            raise StagingRoutingError("Phải chọn nhà in thay thế hợp lệ.")
        if selected_provider == original:
            raise StagingRoutingError(
                "Chế độ đổi nhà in yêu cầu nhà in mới khác nhà in Teeinblue."
            )
        chosen = selected_provider
        comment = (reason or "").strip()
        if not 10 <= len(comment) <= 250:
            raise StagingRoutingError(
                "Cần ghi lý do đổi nhà in từ 10–250 ký tự, không chứa thông tin khách."
            )
    mapping = ProviderProductMapping.objects.filter(
        source_sku=line.fulfilled_sku.strip(),
        source_variant=line.variant_title.strip(),
        provider__code=chosen,
    ).select_related("provider").first()
    # Drafts may reference an incomplete mapping, with a visible BLOCKER.
    # Never treat an incomplete draft as authorization to send.
    previous = StagingRoutingPlan.objects.select_for_update().filter(line=line).first()
    if previous:
        previous.original_provider = original
        previous.selected_provider = chosen
        previous.routing_mode = mode
        previous.mapping = mapping
        previous.reason = comment
        previous.assignment_version = source.version
        previous.status = StagingRoutingPlan.DRAFT
        previous.selected_by = actor
        previous.save()
        plan = previous
    else:
        plan = StagingRoutingPlan.objects.create(
            line=line, original_provider=original, selected_provider=chosen,
            routing_mode=mode, mapping=mapping, reason=comment,
            assignment_version=source.version, selected_by=actor,
        )
    StagingRoutingEvent.objects.create(
        line=line, actor=actor,
        event_type="ROUTING_DRAFT_SAVED",
        original_provider=original, selected_provider=chosen,
        description=(
            "Giữ nhà in mặc định; chưa gửi API."
            if mode == StagingRoutingPlan.ORIGINAL else
            "Lưu nhà in thay thế; chưa gửi API."
        ),
    )
    return plan


def evaluate_staging_routing_line(line):
    """Read-only current choice and safe warnings to display."""
    source = TeeinblueProviderAssignment.objects.filter(line=line).first()
    draft = StagingRoutingPlan.objects.filter(line=line).first()
    origin = source.assigned_provider if source else ""
    mode = ""
    selected = origin
    if draft is not None and source is not None:
        if draft.status == StagingRoutingPlan.DRAFT and (
            draft.assignment_version == source.version
            and draft.original_provider == origin
        ):
            mode = draft.routing_mode
            selected = draft.selected_provider
        else:
            mode = "STALE"
            selected = origin
    issues = []
    if not source:
        issues.append("Chưa có xác nhận nhà in gốc được gắn trong Teeinblue Product Base.")
    elif source.source_method == TeeinblueProviderAssignment.STAFF_PRODUCT_BASE:
        issues.append("Nguồn do nhân viên ghi nhận, chưa đối chiếu trực tiếp API Teeinblue.")
    if mode == "STALE":
        issues.append("Thông tin nhà in nguồn đã đổi; cần lựa chọn điều phối lại.")
    state = classify_staging_order(
        line.order, getattr(line.order, "fulfillment_snapshot", None)
    )
    if state in ("FULFILLED", "FULFILLED_STAGING"):
        issues.append("Shopify có bằng chứng Fulfilled/tracking, không chuyển hoặc gửi lại.")
    elif state != "STAFF_REVIEW":
        issues.append("Cần xác minh lại Shopify snapshot và Fulfillment Orders.")
    mapping = None
    mapping_review = None
    if selected:
        mapping = ProviderProductMapping.objects.filter(
            source_sku=line.fulfilled_sku.strip(),
            source_variant=line.variant_title.strip(),
            provider__code=selected,
        ).select_related("provider").first()
        mapping_review = assess_mapping(mapping, selected)
        issues.extend(mapping_review["issues"])
    issues.append("Cần xác minh file in print-ready và tình trạng chưa gửi tại nhà in gốc.")
    issues.append("Chưa có quyền gửi production; yêu cầu phê duyệt và chống gửi trùng.")
    return {
        "source": source, "plan": draft,
        "source_provider": origin, "selected_provider": selected,
        "mode": mode or ("ORIGINAL" if source else "UNASSIGNED"),
        "shopify_state": state,
        "mapping": mapping,
        "mapping_review": mapping_review,
        "issues": issues,
        "send_allowed": False,
        "live_dispatch_enabled": False,
    }
