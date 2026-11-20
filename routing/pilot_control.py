"""Controlled Warmistry pilot lifecycle — strictly NO provider HTTP writes.

Only one Shopify staging line can have a pilot intent or idempotency
reservation. The maximum number of *lifetime* intents is two. A human
owner's OFFLINE review is not approval to incur manufacturing charges.
All decisions are checked against current immutable source/mapping facts.
"""
import hashlib
import json
import re

from django.db import IntegrityError, transaction
from django.utils import timezone

from shopify_staging.models import ShopifyLineStaging
from .audit import classify_staging_order
from .mapping_quality import assess_mapping
from .teeinblue_artwork_sync import stored_artwork_report
from .models import (
    PilotDispatchEvent, PilotDispatchIntent, PilotDispatchReservation,
    ProviderManualVerification, ProviderProductMapping,
    StagingRoutingPlan, TeeinblueProviderAssignment, TeeinblueOrderReconciliation,
    PrintifyOrderObservation,
)


class PilotGateError(ValueError):
    pass


def _staff(actor):
    if not actor or not actor.is_authenticated or not actor.is_active or not actor.is_staff:
        raise PilotGateError("Chỉ nhân viên có quyền mới được thao tác trên pilot.")


def _owner(actor):
    _staff(actor)
    if not actor.is_superuser:
        raise PilotGateError("Chỉ chủ sở hữu (Django superuser) được rà soát pilot.")


def _has_sensitive_text(value):
    return any(x in value.lower() for x in ("@", "https://", "http://", "token=", "apikey", "password="))


def route_fingerprint(line, source=None, plan=None, mapping=None):
    """Unique source+route+catalog snapshot; no customer PII or artwork URL."""
    if source is None:
        source = TeeinblueProviderAssignment.objects.filter(line=line).first()
    if plan is None:
        plan = StagingRoutingPlan.objects.filter(line=line).first()
    if plan is None or source is None:
        raise PilotGateError("Chưa có nguồn Teeinblue và lựa chọn điều phối.")
    if mapping is None:
        mapping = ProviderProductMapping.objects.filter(
            source_sku=line.fulfilled_sku.strip(),
            source_variant=line.variant_title.strip(),
            provider__code=plan.selected_provider,
        ).select_related("provider").first()
    info = {
        "line_id": line.pk, "line_gid": line.shopify_line_gid,
        "order_id": line.order_id,
        "sku": line.fulfilled_sku.strip(), "variant": line.variant_title.strip(),
        "quantity": line.quantity,
        "source": source.assigned_provider, "source_version": source.version,
        "source_method": source.source_method, "source_reference": source.source_reference,
        "mode": plan.routing_mode, "provider": plan.selected_provider,
        "plan_version": plan.assignment_version,
        "plan_status": plan.status,
        "mapping_id": mapping.pk if mapping else None,
        "catalog_item_id": mapping.catalog_item_id if mapping else "",
        "variant_id": mapping.variant_id if mapping else "",
        "print_provider_id": mapping.print_provider_id if mapping else "",
        "print_area_key": mapping.print_area_key if mapping else "",
        "mapping_active": mapping.is_active if mapping else False,
        "mapping_verified": mapping.is_verified if mapping else False,
        "provider_active": mapping.provider.active if mapping else False,
        "teeinblue_evidence_fingerprint": (
            TeeinblueOrderReconciliation.objects.filter(order=line.order)
            .values_list("evidence_fingerprint", flat=True).first() or ""
        ),
    }
    artwork = stored_artwork_report(line.order)
    if artwork:
        # Include new comparison facts without changing old fingerprints for
        # orders that have not yet used this feature.
        info["artwork_comparison"] = {
            "stale": artwork["stale"],
            "rows": artwork["rows"],
            "remote_count": artwork["remote_count"],
            "unmatched_remote_count": artwork["unmatched_remote_count"],
        }
    payload = json.dumps(info, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def assess_pilot_gates(line, *, own_printify_observation=None):
    """Read only. OFFLINE-reviewed != production or print-ready authorization."""
    order = line.order
    source = TeeinblueProviderAssignment.objects.filter(line=line).first()
    plan = StagingRoutingPlan.objects.filter(line=line).first()
    latest = line.manual_verifications.order_by("-verified_at", "-pk").first()
    snapshot = getattr(order, "fulfillment_snapshot", None)
    state = classify_staging_order(order, snapshot)
    teeinblue = TeeinblueOrderReconciliation.objects.filter(order=order).first()
    teeinblue_fulfilled = bool(
        teeinblue and teeinblue.fulfillment_status.strip().lower()
        in ("fulfilled", "partially_fulfilled", "shipped")
    )
    failures = []
    observed = PrintifyOrderObservation.objects.filter(order=order)
    if own_printify_observation:
        observed = observed.exclude(shop_id=own_printify_observation[0], provider_order_id=own_printify_observation[1])
    provider_observed = observed.exists()
    if provider_observed:
        failures.append("Đã có đơn Printify liên kết; cần đối soát từng dòng, khóa pilot để tránh gửi trùng.")
    artwork = stored_artwork_report(order)
    artwork_conflict = False
    if artwork:
        row = next((x for x in artwork["rows"] if x["line_pk"] == line.pk), None)
        artwork_conflict = bool(
            artwork["stale"] or artwork["unmatched_remote_count"]
            or not row or row["match"] != "MATCHED_CUSTOMIZATION"
            or row["sku_status"] == "MISMATCH"
            or row["quantity_status"] == "MISMATCH"
            or row["variant_status"] == "MISMATCH"
        )
        if artwork_conflict:
            failures.append("Đối chiếu customization/SKU/số lượng/biến thể chưa khớp hoặc đã cũ.")
    if teeinblue_fulfilled:
        failures.append(
            "Teeinblue Seller API báo đơn Fulfilled/Shipped: khóa pilot để tránh gửi trùng."
        )
    if state != "STAFF_REVIEW":
        failures.append(f"Shopify không đủ bằng chứng đối soát an toàn: {state}.")
    if source is None:
        failures.append("Chưa ghi nhận nhà in gốc từ Product Base Teeinblue.")
    if plan is None or plan.status != StagingRoutingPlan.DRAFT:
        failures.append("Chưa có lựa chọn điều phối DRAFT hợp lệ.")
    if source and plan and (
        plan.original_provider != source.assigned_provider
        or plan.assignment_version != source.version
    ):
        failures.append("Tuyến đã cũ so với bản ghi nhà in Teeinblue.")
    if source and plan and plan.routing_mode == StagingRoutingPlan.ORIGINAL:
        if plan.selected_provider != source.assigned_provider:
            failures.append("ORIGINAL phải giữ nhà in Teeinblue.")
    if source and plan and plan.routing_mode == StagingRoutingPlan.OVERRIDE:
        if plan.selected_provider == source.assigned_provider:
            failures.append("OVERRIDE phải khác nhà in Teeinblue.")
    if not line.fulfilled_sku.strip() or not line.variant_title.strip():
        failures.append("Thiếu SKU/variant nguồn.")
    if plan and source and plan.routing_mode not in (StagingRoutingPlan.ORIGINAL, StagingRoutingPlan.OVERRIDE):
        failures.append("Chế độ điều phối không hợp lệ.")
    if latest and source and latest.verified_at < source.observed_at:
        failures.append("Nhà in Product Base thay đổi sau lần xác minh nhà in gốc.")
    if latest and snapshot and latest.snapshot_checked_at != snapshot.checked_at:
        failures.append("Snapshot Shopify khác thời điểm nhân viên đã xác minh.")
    mapping = None
    if plan:
        mapping = ProviderProductMapping.objects.filter(
            source_sku=line.fulfilled_sku.strip(),
            source_variant=line.variant_title.strip(),
            provider__code=plan.selected_provider,
        ).select_related("provider").first()
        if plan.mapping_id != (mapping.pk if mapping else None):
            failures.append("Mapping hiện tại khác mapping đã chọn trong routing draft.")
        quality = assess_mapping(mapping, plan.selected_provider)
        if quality["status"] != "LOCAL_COMPLETE":
            failures.append("Mapping nhà in đích chưa đủ trường xác minh nội bộ.")
    if latest is None:
        failures.append("Chưa có biên bản tình trạng gửi nhà in gốc.")
    else:
        if source and latest.original_provider != source.assigned_provider:
            failures.append("Biên bản nhà in gốc không trùng Teeinblue Product Base.")
        if latest.source_state not in (
            ProviderManualVerification.NOT_SENT,
            ProviderManualVerification.CANCELLED,
        ):
            failures.append("Nhà in gốc chưa được nhân viên xác minh chưa gửi/đã hủy.")
    failures.extend([
        "Chưa chứng minh file in print-ready theo nhà in và vùng in thực tế.",
        "Chưa xác nhận chi phí/địa chỉ vận chuyển và hợp đồng API tạo đơn.",
        "Chưa có xác minh độc lập rằng Teeinblue không gửi đơn pilot song song.",
        "Live transport chưa được kích hoạt; đây chỉ là đánh giá nội bộ.",
    ])
    # Informational blockers remain even for reviewed offline pilots.
    fp = route_fingerprint(line, source, plan, mapping) if source and plan else ""
    return {
        "shopify_state": state,
        "source": source, "plan": plan, "mapping": mapping,
        "latest_evidence": latest, "fingerprint": fp,
        "issues": failures,
        "hard_blocked": bool(
            provider_observed or teeinblue_fulfilled or artwork_conflict or state != "STAFF_REVIEW" or not source or not plan
            or plan.status != StagingRoutingPlan.DRAFT
            or (source and plan and (
                plan.assignment_version != source.version
                or plan.original_provider != source.assigned_provider
            ))
            or not line.fulfilled_sku.strip() or not line.variant_title.strip()
            or (source and plan and (
                plan.routing_mode not in (StagingRoutingPlan.ORIGINAL, StagingRoutingPlan.OVERRIDE)
                or (plan.routing_mode == StagingRoutingPlan.ORIGINAL
                    and plan.selected_provider != source.assigned_provider)
                or (plan.routing_mode == StagingRoutingPlan.OVERRIDE
                    and plan.selected_provider == source.assigned_provider)
            ))
            or (plan and (not mapping or plan.mapping_id != (mapping.pk if mapping else None)))
            or (mapping and assess_mapping(mapping, plan.selected_provider)["status"] != "LOCAL_COMPLETE")
            or not latest or (latest and (
                (source and latest.verified_at < source.observed_at)
                or (snapshot and latest.snapshot_checked_at != snapshot.checked_at)
                or
                latest.source_state not in (
                    ProviderManualVerification.NOT_SENT,
                    ProviderManualVerification.CANCELLED,
                ) or (source and latest.original_provider != source.assigned_provider)
            ))
        ),
        "can_send": False,
    }


def _log(intent, actor, event, description):
    return PilotDispatchEvent.objects.create(
        intent=intent, actor=actor, event_type=event, description=description
    )


@transaction.atomic
def request_pilot_review(*, line_id, actor, rationale, confirmed):
    """Allow max two selected new lines; no actual order or approval yet."""
    _staff(actor)
    if confirmed is not True:
        raise PilotGateError("Cần xác nhận đơn này chỉ là yêu cầu pilot, không gửi API.")
    text = (rationale or "").strip()
    if not 12 <= len(text) <= 200 or _has_sensitive_text(text):
        raise PilotGateError("Lý do pilot phải dài 12–200 ký tự, không nhập token/email/URL.")
    line = ShopifyLineStaging.objects.select_for_update().select_related("order").get(pk=line_id)
    gate = assess_pilot_gates(line)
    if gate["shopify_state"] in ("FULFILLED", "FULFILLED_STAGING"):
        raise PilotGateError("Đơn đã có bằng chứng Fulfilled/tracking; không tạo pilot.")
    if PrintifyOrderObservation.objects.filter(order=line.order).exists():
        raise PilotGateError("Đã có đơn Printify liên kết; không tạo pilot mới.")
    if TeeinblueOrderReconciliation.objects.filter(
        order=line.order, fulfillment_status__iexact="fulfilled"
    ).exists():
        raise PilotGateError("Teeinblue Seller API đã báo Fulfilled; không tạo pilot.")
    if not gate["source"] or not gate["plan"]:
        raise PilotGateError("Cần xác nhận Product Base và lưu lựa chọn ORIGINAL/OVERRIDE trước.")
    if gate["plan"].status != StagingRoutingPlan.DRAFT:
        raise PilotGateError("Routing draft đã cũ. Hãy ghi nhận lại trước.")
    if PilotDispatchIntent.objects.filter(line=line).exists():
        raise PilotGateError("Dòng này đã có pilot intent. Không mở thêm để tránh trùng.")
    used_slots = set(PilotDispatchIntent.objects.values_list("slot_number", flat=True))
    slot = next((n for n in (1, 2) if n not in used_slots), None)
    if slot is None:
        raise PilotGateError("Đã đạt giới hạn 2 dòng pilot được phân bổ.")
    fingerprint = gate["fingerprint"]
    if not fingerprint:
        raise PilotGateError("Thiếu fingerprint điều phối.")
    reference = "WARMISTRY-PILOT-" + hashlib.sha256(
        f"{line.pk}|{line.shopify_line_gid}|{fingerprint}".encode()
    ).hexdigest()[:24].upper()
    try:
        # Database UNIQUE(slot_number) prevents two concurrent requests
        # from ever occupying the same slot.
        with transaction.atomic():
            intent = PilotDispatchIntent.objects.create(
                line=line, slot_number=slot,
                route_fingerprint=fingerprint,
                provider=gate["plan"].selected_provider,
                mode=gate["plan"].routing_mode, rationale=text,
                reference=reference, requested_by=actor,
            )
    except IntegrityError as exc:
        raise PilotGateError("Slot pilot đã được tiến trình khác sử dụng; tải lại trang.") from exc
    _log(intent, actor, "PILOT_REQUESTED", "Đăng ký một dòng pilot để rà soát; không gửi API.")
    return intent


@transaction.atomic
def review_pilot_offline(*, intent_id, actor, confirmed):
    """Independent owner check of a pilot. NOT authorization to manufacture."""
    _owner(actor)
    if confirmed is not True:
        raise PilotGateError("Chủ sở hữu cần xác nhận đây chỉ là rà soát nội bộ.")
    intent = PilotDispatchIntent.objects.select_for_update().select_related(
        "line__order"
    ).get(pk=intent_id)
    if intent.status != PilotDispatchIntent.REQUESTED:
        raise PilotGateError("Pilot không ở trạng thái chờ rà soát.")
    if intent.requested_by_id == actor.pk:
        raise PilotGateError("Người yêu cầu và người rà soát phải khác nhau.")
    gate = assess_pilot_gates(intent.line)
    if gate["hard_blocked"] or gate["fingerprint"] != intent.route_fingerprint:
        raise PilotGateError(
            "Thông tin nguồn/Shopify/mapping không đủ tin cậy hoặc đã thay đổi."
        )
    intent.status = PilotDispatchIntent.REVIEWED
    intent.reviewed_by = actor
    intent.reviewed_at = timezone.now()
    intent.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    _log(intent, actor, "REVIEWED_OFFLINE", "Owner đã rà soát; chưa phê duyệt chi phí hay gửi nhà in.")
    return intent


@transaction.atomic
def reserve_pilot_offline(*, intent_id, actor, confirmed):
    """Create or reuse one unique idempotency reference, NO network transmission."""
    _owner(actor)
    if confirmed is not True:
        raise PilotGateError("Chưa xác nhận chỉ tạo reservation offline.")
    intent = PilotDispatchIntent.objects.select_for_update().select_related(
        "line__order"
    ).get(pk=intent_id)
    if intent.status != PilotDispatchIntent.REVIEWED:
        raise PilotGateError("Pilot phải được owner rà soát trước.")
    gate = assess_pilot_gates(intent.line)
    if gate["hard_blocked"] or gate["fingerprint"] != intent.route_fingerprint:
        raise PilotGateError("Nguồn, nhà in hoặc snapshot thay đổi; không reserve.")
    existing = PilotDispatchReservation.objects.select_for_update().filter(
        line=intent.line
    ).first()
    if existing:
        if existing.intent_id != intent.pk or existing.request_fingerprint != intent.route_fingerprint:
            raise PilotGateError("Đã có reservation khác cho dòng này; khóa trùng.")
        return existing, False
    reservation = PilotDispatchReservation.objects.create(
        intent=intent, line=intent.line,
        idempotency_key="WPOD-OFFLINE-" + hashlib.sha256(
            f"{intent.reference}|{intent.route_fingerprint}".encode()
        ).hexdigest()[:40].upper(),
        request_fingerprint=intent.route_fingerprint, created_by=actor,
    )
    _log(intent, actor, "RESERVED_OFFLINE", "Giữ mã idempotency nội bộ; không gọi Create Order.")
    return reservation, True


@transaction.atomic
def revoke_pilot(*, intent_id, actor):
    _owner(actor)
    intent = PilotDispatchIntent.objects.select_for_update().get(pk=intent_id)
    from .models import DreamshipDispatch, PrintifyPilotSubmission
    if DreamshipDispatch.objects.filter(intent=intent).exists():
        raise PilotGateError("Đã có lần gửi Dreamship. Cần đối soát với nhà in.")
    if PrintifyPilotSubmission.objects.filter(intent=intent).exclude(
        state__in=(PrintifyPilotSubmission.PREPARED, PrintifyPilotSubmission.APPROVED)
    ).exists():
        raise PilotGateError("Đã có lần Create; không thu hồi thay cho hủy đơn. Cần đối soát Printify.")
    if intent.status == PilotDispatchIntent.REVOKED:
        return intent
    intent.status = PilotDispatchIntent.REVOKED
    intent.save(update_fields=["status"])
    _log(intent, actor, "REVOKED", "Thu hồi pilot; không tái sử dụng slot.")
    return intent


def pilot_status(line):
    intent = PilotDispatchIntent.objects.filter(line=line).first()
    gate = assess_pilot_gates(line)
    exists = bool(intent)
    return {
        "intent": intent,
        "gate": gate,
        "fresh": bool(exists and intent.route_fingerprint == gate["fingerprint"]
                      and not gate["hard_blocked"]),
        "can_send": False,
        "has_reservation": PilotDispatchReservation.objects.filter(line=line).exists(),
    }
