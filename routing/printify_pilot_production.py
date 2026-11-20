"""Opt-in Printify pilot: prepare, approve, Create, reconcile, Send.

No production HTTP call on page load, test, or configuration alone.
A distinct superuser must explicitly approve a specific pilot and manually
confirm source isolation, Printify Manual order approval, artwork placement,
merchant currency, and maximum cost. Only a single US unit with one print
area is supported. Create and Send are separately claimed in the DB before
any request. Uncertain writes are NEVER retried automatically.
"""
import hashlib
import hmac
import json
import os
import re
from datetime import timedelta

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .automatic_artwork import inspect_stored_design, _printify_area, AutoArtworkError
from .models import (
    PilotDispatchIntent, PilotDispatchReservation, PilotDispatchEvent,
    PrintifyPilotSubmission, PrintifyOrderObservation, ProviderManualVerification,
    TeeinblueOrderReconciliation,
)
from .pilot_control import assess_pilot_gates, route_fingerprint
from .printify_catalog import _headers, _positive_id
from .printify_order_observation import parse_printify_order, save_observation, _safe_id
from .provider_api import ProviderProbeError, _get_json
from .shopify_pilot_source import read_pilot_recipient
from .teeinblue_artwork_sync import compare_lines
from .teeinblue_reconciliation import (
    normalize_order, _assert_matches_shopify, TeeinblueReconcileError,
)
from .teeinblue_seller import fetch_order_detail
from .teeinblue_readonly import TeeinblueReadError

BASE = "https://api.printify.com/v1/shops"
MAX_APPROVAL_MINUTES = 20


def live_enabled():
    return os.getenv("PRINTIFY_PILOT_LIVE_ENABLED", "").strip() == "YES"


def _owner(actor):
    if not actor or not actor.is_authenticated or not actor.is_active or not actor.is_superuser:
        raise ProviderProbeError("Chỉ chủ sở hữu có quyền thao tác pilot Printify.")


def _require_live():
    if not live_enabled():
        raise ProviderProbeError("Printify Live bị khóa; chưa gọi API ghi.")


def _shop():
    if os.getenv("PRINTIFY_PILOT_CURRENCY", "").strip() != "USD":
        raise ProviderProbeError("Cần xác minh tiền tệ shop Printify là USD và cấu hình riêng.")
    return str(_positive_id(os.getenv("PRINTIFY_PILOT_SHOP_ID", ""), "Printify Pilot Shop ID"))


def _digest(value):
    # HMAC, not a raw address hash: no recipient or artwork URL persisted.
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return hmac.new(settings.SECRET_KEY.encode(), encoded, hashlib.sha256).hexdigest()


def _event(intent, actor, event, detail):
    PilotDispatchEvent.objects.create(intent=intent, actor=actor, event_type=event, description=detail)


def _intent(intent_id):
    return PilotDispatchIntent.objects.select_related(
        "line__order", "requested_by", "reviewed_by",
    ).get(pk=intent_id)


def _check_local(intent, *, own_observation=None):
    line = intent.line
    if intent.provider != "PRINTIFY" or intent.status != PilotDispatchIntent.REVIEWED:
        raise ProviderProbeError("Chỉ pilot Printify đã rà soát độc lập mới được chuẩn bị.")
    if not intent.reviewed_by_id or intent.reviewed_by_id == intent.requested_by_id:
        raise ProviderProbeError("Pilot thiếu rà soát độc lập.")
    if not PilotDispatchReservation.objects.filter(
        intent=intent, line=line, request_fingerprint=intent.route_fingerprint
    ).exists():
        raise ProviderProbeError("Chưa có mã chống trùng offline hợp lệ.")
    gate = assess_pilot_gates(line, own_printify_observation=own_observation)
    if gate["hard_blocked"] or gate["fingerprint"] != intent.route_fingerprint:
        raise ProviderProbeError("Pilot chưa đủ điều kiện hoặc nguồn/mapping/snapshot đã đổi.")
    if not gate["plan"] or gate["plan"].selected_provider != "PRINTIFY":
        raise ProviderProbeError("Tuyến hiện tại không phải Printify.")
    note = gate["latest_evidence"]
    if (not note or note.source_state != ProviderManualVerification.NOT_SENT
            or note.requested_provider != "PRINTIFY"):
        raise ProviderProbeError(
            "Pilot thật chỉ nhận dòng đã xác minh CHƯA GỬI nhà in gốc. "
            "Đơn đã gửi/hủy cần đối soát riêng."
        )
    if line.quantity != 1 or line.order.lines.count() != 1:
        raise ProviderProbeError("Pilot Printify chỉ hỗ trợ đơn có đúng một dòng, số lượng 1.")
    return gate


def _verify_teeinblue(line):
    order = line.order
    known = TeeinblueOrderReconciliation.objects.filter(order=order).first()
    if not known:
        raise ProviderProbeError("Chưa liên kết đơn Teeinblue đã xác minh.")
    try:
        raw = fetch_order_detail(known.teeinblue_order_id, include_customization=True)
        n = normalize_order(raw)
        _assert_matches_shopify(n, order, os.getenv("SHOPIFY_SHOP", "").strip())
        if n["teeinblue_order_id"] != known.teeinblue_order_id:
            raise ProviderProbeError("Teeinblue trả ID khác liên kết đã lưu.")
        if (n["financial_status"].lower() != "paid"
                or n["fulfillment_status"].lower() != "unfulfilled"):
            raise ProviderProbeError("Teeinblue không còn paid/unfulfilled.")
        report = compare_lines(list(order.lines.order_by("pk")), raw)
    except (TeeinblueReadError, TeeinblueReconcileError) as exc:
        raise ProviderProbeError("Không đối soát được Teeinblue hiện tại.") from exc
    rows = [x for x in report["rows"] if x["line_pk"] == line.pk]
    if (len(rows) != 1 or report["unmatched_remote_count"]
            or rows[0]["match"] != "MATCHED_CUSTOMIZATION"
            or rows[0]["sku_status"] != "FULFILLED_SKU_MATCH"
            or rows[0]["quantity_status"] != "MATCH"
            or rows[0]["variant_status"] == "MISMATCH"):
        raise ProviderProbeError("Dòng Teeinblue chưa khớp customization/SKU/số lượng.")
    return n["evidence_fingerprint"]


def _quote(shop_id, item, address):
    """Documented cost-calculation POST, not an order creation endpoint."""
    line = {k: item[k] for k in ("blueprint_id", "print_provider_id", "variant_id", "quantity", "external_id")}
    try:
        response = requests.post(
            f"{BASE}/{shop_id}/orders/shipping.json", headers=_headers(),
            json={"line_items": [line], "address_to": address},
            timeout=25, allow_redirects=False,
        )
        if not 200 <= response.status_code < 300:
            raise ProviderProbeError(f"Printify shipping quote HTTP {response.status_code}.")
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ProviderProbeError("Không lấy được báo giá vận chuyển Printify.") from exc
    if not isinstance(data, dict) or type(data.get("standard")) is not int or data["standard"] < 0:
        raise ProviderProbeError("Printify chưa trả báo giá standard hợp lệ.")
    return data["standard"]


def _build(intent, *, own_observation=None):
    """Fresh, in-memory request. Private payload is never returned to a view."""
    gate = _check_local(intent, own_observation=own_observation)
    line = intent.line
    shop_id = _shop()
    source_fp = _verify_teeinblue(line)
    address = read_pilot_recipient(line)
    mapping = gate["mapping"]
    try:
        catalog = _printify_area(mapping)
        file = inspect_stored_design(line)
    except AutoArtworkError as exc:
        raise ProviderProbeError("Không kiểm tra được file in gốc.") from exc
    area = catalog.get("area")
    if (not area or len(catalog.get("areas", [])) != 1
            or file["width_px"] < area["width_px"] or file["height_px"] < area["height_px"]):
        raise ProviderProbeError("File/vùng in không đủ điều kiện pilot một mặt; không tự crop.")
    item = {
        "blueprint_id": catalog["blueprint_id"],
        "print_provider_id": catalog["provider_id"],
        "variant_id": catalog["variant_id"],
        "quantity": 1,
        "external_id": intent.reference + "-L1",
        "print_areas": {area["position"]: line.design_url},
    }
    payload = {
        "external_id": intent.reference, "label": line.order.order_name,
        "line_items": [item], "shipping_method": 1,
        "is_printify_express": False, "is_economy_shipping": False,
        "send_shipping_notification": False, "address_to": address,
    }
    shipping = _quote(shop_id, item, address)
    fingerprint = _digest({
        "shop_id": shop_id, "payload": payload, "source": source_fp,
        "route": gate["fingerprint"], "file": file["sha256"],
        "area": area, "shipping": shipping,
        "source_note": gate["latest_evidence"].pk,
        "snapshot_at": line.order.fulfillment_snapshot.checked_at.isoformat(),
    })
    return {
        "shop_id": shop_id, "payload": payload, "digest": fingerprint,
        "shipping_minor": shipping, "file_sha256": file["sha256"],
        "route_fingerprint": gate["fingerprint"],
    }


def _fresh(record):
    return record.prepared_at >= timezone.now() - timedelta(minutes=MAX_APPROVAL_MINUTES)


def prepare_pilot(*, intent_id, actor):
    _owner(actor)
    intent = _intent(intent_id)
    existing = PrintifyPilotSubmission.objects.filter(intent=intent).first()
    if existing and existing.state not in (PrintifyPilotSubmission.PREPARED, PrintifyPilotSubmission.APPROVED):
        raise ProviderProbeError("Đã có lần gửi hoặc trạng thái chưa rõ; chỉ đối soát, không tạo lại.")
    prepared = _build(intent)
    with transaction.atomic():
        locked = PilotDispatchIntent.objects.select_for_update().get(pk=intent.pk)
        _check_local(_intent(locked.pk))
        record, created = PrintifyPilotSubmission.objects.select_for_update().get_or_create(
            intent=locked, defaults={
                "external_id": intent.reference,
                "shop_id": prepared["shop_id"], "payload_digest": prepared["digest"],
                "route_fingerprint": prepared["route_fingerprint"],
                "file_sha256": prepared["file_sha256"], "shipping_minor": prepared["shipping_minor"],
                "prepared_at": timezone.now(),
            },
        )
        if not created:
            if record.state not in (record.PREPARED, record.APPROVED):
                raise ProviderProbeError("Đã có lần gửi; không chuẩn bị lại.")
            for field in ("shop_id", "payload_digest", "route_fingerprint", "file_sha256", "shipping_minor"):
                key = "digest" if field == "payload_digest" else field
                setattr(record, field, prepared[key])
            record.state = record.PREPARED
            record.approved_by = None
            record.approved_at = None
            record.cost_ceiling_minor = None
            record.prepared_at = timezone.now()
            record.save()
        _event(locked, actor, "PRINTIFY_PREPARED", "Đã kiểm tra nguồn/file và báo giá standard; chưa Create.")
        return record


@transaction.atomic
def approve_pilot(*, intent_id, actor, max_cost_minor, confirmed):
    _owner(actor)
    if confirmed is not True or type(max_cost_minor) is not int or not 1 <= max_cost_minor <= 100000:
        raise ProviderProbeError("Cần duyệt trần chi phí USD hợp lệ và xác nhận điều kiện pilot.")
    record = PrintifyPilotSubmission.objects.select_for_update().select_related("intent").get(intent_id=intent_id)
    if record.state != record.PREPARED or not _fresh(record):
        raise ProviderProbeError("Báo giá chưa có hoặc đã cũ; chuẩn bị lại.")
    if max_cost_minor < record.shipping_minor:
        raise ProviderProbeError("Trần tổng chi phí không thể thấp hơn phí vận chuyển.")
    _check_local(_intent(intent_id))
    record.state = record.APPROVED
    record.cost_ceiling_minor = max_cost_minor
    record.approved_by = actor
    record.approved_at = timezone.now()
    record.save()
    _event(record.intent, actor, "PRINTIFY_COST_APPROVED", "Owner duyệt trần chi phí, Manual và nguồn độc quyền; chưa Create.")
    return record


def _claim(record, actor, *, expected, next_state, event, own_observation=None):
    """Commit claim before network; any lost response leaves a non-retryable state."""
    with transaction.atomic():
        current = PrintifyPilotSubmission.objects.select_for_update().select_related("intent").get(pk=record.pk)
        if current.state != expected or current.payload_digest != record.payload_digest:
            raise ProviderProbeError("Trạng thái hồ sơ đã đổi; không gửi lại.")
        if (current.approved_by_id != actor.pk or not current.approved_at
                or not _fresh(current) or current.cost_ceiling_minor is None
                or current.cost_ceiling_minor != record.cost_ceiling_minor
                or current.approved_at != record.approved_at
                or current.prepared_at != record.prepared_at):
            raise ProviderProbeError("Chỉ owner đã duyệt hồ sơ được gửi.")
        _check_local(_intent(current.intent_id), own_observation=own_observation)
        count = PrintifyPilotSubmission.objects.filter(
            pk=current.pk, state=expected, payload_digest=current.payload_digest
        ).update(state=next_state, updated_at=timezone.now())
        if count != 1:
            raise ProviderProbeError("Yêu cầu đã được xử lý; không gửi trùng.")
        _event(current.intent, actor, event, "Đã giữ quyền gửi duy nhất trước khi gọi API.")


def _finish(record, actor, *, expected, state, code="", provider_id="", status=""):
    with transaction.atomic():
        current = PrintifyPilotSubmission.objects.select_for_update().select_related("intent").get(pk=record.pk)
        if current.state != expected:
            raise ProviderProbeError("Trạng thái gửi đã đổi; đối soát thủ công.")
        current.state = state
        current.last_result = code
        if provider_id:
            current.provider_order_id = provider_id
        if status:
            current.provider_status = status
        current.save()
        _event(current.intent, actor, state, f"Kết quả an toàn: {code or state}; không tự retry.")
        return current


def create_pilot_order(*, intent_id, actor, typed_reference, confirmed):
    _owner(actor)
    _require_live()
    record = PrintifyPilotSubmission.objects.select_related("intent").get(intent_id=intent_id)
    if (record.state != record.APPROVED or not _fresh(record)
            or record.approved_by_id != actor.pk or typed_reference != record.external_id
            or confirmed is not True):
        raise ProviderProbeError("Cần hồ sơ APPROVED còn hạn và xác nhận đúng mã pilot.")
    prepared = _build(_intent(intent_id))
    if prepared["digest"] != record.payload_digest or prepared["shop_id"] != record.shop_id:
        raise ProviderProbeError("Dữ liệu/giá/file đã đổi sau phê duyệt; chuẩn bị lại.")
    # Never trust a generic production transport or enable via background tasks.
    _claim(record, actor, expected=record.APPROVED, next_state=record.CREATE_IN_FLIGHT,
           event="PRINTIFY_CREATE_CLAIMED")
    try:
        response = requests.post(
            f"{BASE}/{record.shop_id}/orders.json",
            headers=_headers(), json=prepared["payload"],
            timeout=30, allow_redirects=False,
        )
        if not 200 <= response.status_code < 300:
            return _finish(record, actor, expected=record.CREATE_IN_FLIGHT,
                           state=record.CREATE_UNKNOWN, code=f"HTTP_{response.status_code}")
        body = response.json()
        pid = _safe_id(body.get("id") if isinstance(body, dict) else None, "Printify Order ID")
    except (requests.RequestException, ValueError, ProviderProbeError):
        return _finish(record, actor, expected=record.CREATE_IN_FLIGHT,
                       state=record.CREATE_UNKNOWN, code="UNKNOWN_RESPONSE")
    return _finish(record, actor, expected=record.CREATE_IN_FLIGHT,
                   state=record.CREATE_REPORTED, code="ID_REPORTED", provider_id=pid)


def _provider_readback(record, provider_id):
    provider_id = _safe_id(provider_id, "Printify Order ID")
    raw = _get_json(f"{BASE}/{record.shop_id}/orders/{provider_id}.json", _headers())
    summary = parse_printify_order(
        raw, expected_id=provider_id, expected_references={record.external_id},
    )
    items = raw["line_items"]
    line = record.intent.line
    # Compare to the reviewed route, not SKU/title. Only a single-unit pilot.
    gate = assess_pilot_gates(line, own_printify_observation=(record.shop_id, provider_id))
    mapping = gate["mapping"]
    if not mapping or len(items) != 1:
        raise ProviderProbeError("Đơn Printify không khớp duy nhất một dòng pilot.")
    item = items[0]
    meta = item.get("metadata")
    ref = item.get("external_id") or (meta.get("external_id") if isinstance(meta, dict) else None)
    if (ref != record.external_id + "-L1" or item.get("quantity") != 1
            or str(item.get("variant_id")) != mapping.variant_id
            or str(item.get("print_provider_id")) != mapping.print_provider_id):
        raise ProviderProbeError("Dòng Printify không khớp mã dòng/variant/xưởng/số lượng.")
    costs = (item.get("cost"), raw.get("total_shipping"), raw.get("total_tax"))
    total = sum(costs) if all(type(x) is int and x >= 0 for x in costs) else None
    return summary, raw, total


def reconcile_pilot(*, intent_id, actor, provider_order_id=""):
    _owner(actor)
    record = PrintifyPilotSubmission.objects.select_related("intent__line__order").get(intent_id=intent_id)
    if record.state not in record.READBACK_STATES:
        raise ProviderProbeError("Chưa có lần Create để đối soát.")
    pid = provider_order_id.strip() or record.provider_order_id
    if record.provider_order_id and pid != record.provider_order_id:
        raise ProviderProbeError("Không thay mã đơn Printify đã ghi nhận.")
    summary, raw, total = _provider_readback(record, pid)
    status = summary["provider_status"]
    with transaction.atomic():
        current = PrintifyPilotSubmission.objects.select_for_update().select_related("intent").get(pk=record.pk)
        if current.state != record.state or (current.provider_order_id and current.provider_order_id != pid):
            raise ProviderProbeError("Trạng thái đã đổi; đọc lại.")
        current.provider_order_id = pid
        current.provider_status = status
        current.actual_total_minor = total
        if status in ("in-production", "fulfilled", "partially-fulfilled"):
            current.state = current.PRODUCTION_CONFIRMED
        elif status in ("sending-to-production", "sending_to_production_delegate",
                        "sending_to_production_delegate_sync"):
            current.state = current.SEND_REPORTED
        elif (status == "on-hold" and current.state in (
                current.CREATE_IN_FLIGHT, current.CREATE_UNKNOWN, current.CREATE_REPORTED, current.CREATED)):
            current.state = current.CREATED
        # A Send timeout never resets to CREATED even if still on-hold.
        current.last_result = "READBACK_VERIFIED"
        current.save()
        if summary["tracking_count"]:
            save_observation(
                order=record.intent.line.order,
                summary={**summary, "shop_id": current.shop_id, "provider_order_id": pid},
                actor=actor,
            )
        _event(current.intent, actor, "PRINTIFY_READBACK", f"GET xác minh trạng thái {status}.")
        return current


def _same_recipient(expected, actual):
    if not isinstance(actual, dict):
        return False
    def clean(s):
        return " ".join(str(s or "").split()).casefold()
    return all(clean(actual.get(k)) == clean(expected[k]) for k in (
        "first_name", "last_name", "address1", "address2", "city", "region", "zip", "country", "email", "phone"
    ))


def send_pilot_to_production(*, intent_id, actor, typed_reference, confirmed):
    _owner(actor)
    _require_live()
    record = PrintifyPilotSubmission.objects.select_related("intent__line__order").get(intent_id=intent_id)
    if (record.state != record.CREATED or not record.provider_order_id
            or record.approved_by_id != actor.pk or typed_reference != record.external_id
            or confirmed is not True or not _fresh(record)):
        raise ProviderProbeError("Cần đơn đã GET xác minh ON HOLD, hồ sơ còn hạn và xác nhận sản xuất.")
    own = (record.shop_id, record.provider_order_id)
    prepared = _build(_intent(intent_id), own_observation=own)
    if prepared["digest"] != record.payload_digest:
        raise ProviderProbeError("Nguồn/file/giá đã đổi; khóa Send, đối soát với owner.")
    summary, raw, total = _provider_readback(record, record.provider_order_id)
    item = raw["line_items"][0]
    if (summary["provider_status"] != "on-hold" or item.get("status") != "on-hold"
            or raw.get("sent_to_production_at") or item.get("sent_to_production_at")
            or summary["shipment_count"] or total is None or record.cost_ceiling_minor is None
            or total > record.cost_ceiling_minor
            or raw.get("shipping_method") != 1
            or not _same_recipient(prepared["payload"]["address_to"], raw.get("address_to"))):
        raise ProviderProbeError("Đơn Printify, địa chỉ, trạng thái hoặc chi phí không khớp phê duyệt.")
    _claim(record, actor, expected=record.CREATED, next_state=record.SEND_IN_FLIGHT,
           event="PRINTIFY_SEND_CLAIMED", own_observation=own)
    try:
        response = requests.post(
            f"{BASE}/{record.shop_id}/orders/{record.provider_order_id}/send_to_production.json",
            headers=_headers(), json={}, timeout=30, allow_redirects=False,
        )
        if not 200 <= response.status_code < 300:
            return _finish(record, actor, expected=record.SEND_IN_FLIGHT,
                           state=record.SEND_UNKNOWN, code=f"HTTP_{response.status_code}")
    except (requests.RequestException, ProviderProbeError):
        return _finish(record, actor, expected=record.SEND_IN_FLIGHT,
                       state=record.SEND_UNKNOWN, code="UNKNOWN_RESPONSE")
    return _finish(record, actor, expected=record.SEND_IN_FLIGHT,
                   state=record.SEND_REPORTED, code="HTTP_ACCEPTED_NEEDS_GET")
