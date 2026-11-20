"""Explicit grouped Dreamship dispatch for a reviewed routing pilot."""
import os
import re

import requests
from django.db import transaction
from django.utils import timezone

from .automatic_artwork import inspect_stored_design
from .dreamship_catalog import inspect_dreamship_item
from .models import (
    DreamshipDispatch, ExternalProviderTracking, PilotDispatchIntent,
    PilotDispatchReservation, ProviderManualVerification, StagingRoutingPlan,
)
from .pilot_control import assess_pilot_gates
from .printify_pilot_production import _verify_teeinblue
from .provider_api import ProviderProbeError
from .shopify_pilot_source import read_pilot_recipient

BASE = "https://api.dreamship.com/v1/orders/"


def dreamship_live_enabled():
    return os.getenv("DREAMSHIP_PILOT_LIVE_ENABLED") == "YES"


def _validate(intent):
    line = intent.line
    report = assess_pilot_gates(line)
    evidence = report["latest_evidence"]
    if (
        intent.provider != "DREAMSHIP"
        or intent.status != PilotDispatchIntent.REVIEWED
        or not intent.reviewed_by_id or intent.reviewed_by_id == intent.requested_by_id
        or report["hard_blocked"] or report["fingerprint"] != intent.route_fingerprint
        or not report["plan"] or report["plan"].selected_provider != "DREAMSHIP"
        or not evidence or evidence.source_state != ProviderManualVerification.NOT_SENT
        or evidence.requested_provider != "DREAMSHIP"
        or line.quantity < 1
        or ExternalProviderTracking.objects.filter(order=line.order, provider="DREAMSHIP").exists()
        or not PilotDispatchReservation.objects.filter(
            intent=intent, line=line, request_fingerprint=intent.route_fingerprint,
        ).exists()
    ):
        raise ProviderProbeError("Pilot Dreamship chưa đủ điều kiện hoặc đã có đơn xưởng liên kết.")
    return report["mapping"]


def send_dreamship(*, intent_id, actor, reference, confirmed):
    if not actor.is_active or not actor.is_superuser or not dreamship_live_enabled() or not confirmed:
        raise ProviderProbeError("Cần chủ sở hữu xác nhận và bật pilot Dreamship.")
    intent = PilotDispatchIntent.objects.select_related("line__order").get(pk=intent_id)
    if reference != intent.reference or DreamshipDispatch.objects.filter(intent=intent).exists():
        raise ProviderProbeError("Sai mã pilot hoặc đơn đã được gửi để đối soát.")
    token = os.getenv("DREAMSHIP_API_KEY", "").strip()
    if not token:
        raise ProviderProbeError("Thiếu cấu hình API Dreamship.")
    group = _order_intents(intent)
    recipient = read_pilot_recipient(
        intent.line, allow_multiple_units=True, allow_other_lines=True,
        additional_lines=tuple(member.line for member in group if member.pk != intent.pk),
    )
    items = []
    for member in group:
        mapping = _validate(member)
        _verify_teeinblue(member.line)
        inspect_stored_design(member.line)
        catalog = inspect_dreamship_item(mapping)
        if not catalog["variant_id_found"] or not catalog["mapping_area_found"]:
            raise ProviderProbeError("Dreamship chưa xác nhận mã biến thể và vùng in trong catalog.")
        if not re.fullmatch(r"[1-9][0-9]{0,17}", mapping.variant_id) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,60}", mapping.print_area_key,
        ):
            raise ProviderProbeError("Mapping Dreamship thiếu variant hoặc vùng in hợp lệ.")
        items.append({
            "item_variant": int(mapping.variant_id), "quantity": member.line.quantity,
            "print_areas": [{"key": mapping.print_area_key, "url": member.line.design_url}],
        })
    payload = {
        "reference_id": intent.reference,
        "shipping_method": "economy",
        "test_order": False,
        "address": {
            "first_name": recipient["first_name"], "last_name": recipient["last_name"],
            "street1": recipient["address1"], "street2": recipient["address2"],
            "city": recipient["city"], "state": recipient["region"],
            "zip": recipient["zip"], "country": recipient["country"],
        },
        "line_items": items,
    }
    with transaction.atomic():
        locked_group = _order_intents(intent, lock=True)
        if [member.pk for member in locked_group] != [member.pk for member in group]:
            raise ProviderProbeError("Nhóm dòng Dreamship đã thay đổi.")
        dispatches = []
        for locked in locked_group:
            _validate(locked)
            dispatch, created = DreamshipDispatch.objects.get_or_create(intent=locked)
            if not created:
                raise ProviderProbeError("Đã có lần gửi Dreamship. Cần đối soát trước.")
            dispatches.append(dispatch)
        dispatch_ids = [attempt.pk for attempt in dispatches]
    try:
        response = requests.post(
            BASE, headers={"Authorization": f"Bearer {token}"}, json=payload,
            timeout=25, allow_redirects=False,
        )
        row = response.json() if response.status_code == 201 else None
        if isinstance(row, dict) and isinstance(row.get("data"), dict):
            row = row["data"]
        remote_id = str(row.get("id", "")) if isinstance(row, dict) else ""
        if (not re.fullmatch(r"[0-9]{1,20}", remote_id)
                or row.get("reference_id") != intent.reference or row.get("test_order") is not False):
            raise ValueError
    except (requests.RequestException, ValueError):
        DreamshipDispatch.objects.filter(pk__in=dispatch_ids).update(state="REVIEW")
        raise ProviderProbeError("Kết quả Dreamship chưa rõ. Đối soát theo mã pilot trước khi xử lý tiếp.")
    with transaction.atomic():
        record, _ = ExternalProviderTracking.objects.get_or_create(
            provider="DREAMSHIP", remote_id=remote_id, defaults={"order": intent.line.order},
        )
        state = "ACCEPTED" if record.order_id == intent.line.order_id else "REVIEW"
        DreamshipDispatch.objects.filter(pk__in=dispatch_ids).update(
            state=state, remote_id=remote_id, updated_at=timezone.now(),
        )
    return DreamshipDispatch.objects.get(intent=intent)


def _order_intents(intent, *, lock=False):
    selected_lines = StagingRoutingPlan.objects.filter(
        line__order_id=intent.line.order_id, selected_provider="DREAMSHIP",
    ).values_list("line_id", flat=True)
    expected_ids = set(selected_lines)
    if intent.line_id not in expected_ids:
        raise ProviderProbeError("Dòng đang mở không được chọn gửi Dreamship.")
    query = PilotDispatchIntent.objects.filter(line_id__in=expected_ids, provider="DREAMSHIP")
    if lock:
        query = query.select_for_update()
    group = list(query.select_related("line__order").order_by("pk"))
    if {member.line_id for member in group} != expected_ids:
        raise ProviderProbeError("Mọi dòng chọn Dreamship cần có hồ sơ pilot đã duyệt.")
    return group
