import os
import re

from .models import DreamshipDispatch, ExternalProviderTracking
from .provider_api import ProviderProbeError, _get_json


def read_tracking(provider, remote_id, order):
    if provider == "DREAMSHIP" and re.fullmatch(r"[0-9]{1,20}", remote_id):
        key = os.getenv("DREAMSHIP_API_KEY", "").strip()
        if not key:
            raise ProviderProbeError("Thiếu cấu hình API Dreamship.")
        row = _get_json(
            f"https://api.dreamship.com/v1/orders/{remote_id}/",
            {"Authorization": f"Bearer {key}"},
        )
        if isinstance(row, dict) and isinstance(row.get("data"), dict):
            row = row["data"]
        expected = order.shopify_order_gid.rsplit("/", 1)[-1]
        if not isinstance(row, dict) or str(row.get("id")) != remote_id or row.get("test_order") is not False:
            raise ProviderProbeError("Dreamship chưa xác minh được liên kết đơn Shopify thật.")
        if str(row.get("platform_id")) != expected and not DreamshipDispatch.objects.filter(
            state="ACCEPTED", remote_id=remote_id, intent__line__order=order,
            intent__reference=row.get("reference_id"),
        ).exists():
            raise ProviderProbeError("Dreamship chưa xác minh được liên kết đơn Shopify thật.")
        shipments = _rows(row, "fulfillments")
        tracking = []
        for shipment in shipments:
            fulfillment_id = str(shipment.get("id", ""))
            if not re.fullmatch(r"[0-9]{1,20}", fulfillment_id):
                raise ProviderProbeError("Dreamship không trả mã kiện hợp lệ.")
            for item in _normalize(_rows(shipment, "trackings"), "tracking_number", "carrier"):
                tracking.append({**item, "fulfillment_id": fulfillment_id})
        return tracking
    if provider == "PRINTWAY" and re.fullmatch(r"PW[A-Za-z0-9-]{1,40}", remote_id):
        key = os.getenv("PRINTWAY_ACCESS_TOKEN", "").strip()
        if not key:
            raise ProviderProbeError("Thiếu cấu hình API Printway.")
        payload = _get_json(
            "https://apis.printway.io/v3/order/detail",
            {"pw-access-token": key}, {"pw_order_id": remote_id},
        )
        rows = payload.get("data") if isinstance(payload, dict) else None
        row = rows[0] if isinstance(rows, list) and len(rows) == 1 else rows
        if (not isinstance(row, dict) or row.get("pw_order_id") != remote_id
                or str(row.get("order_name", "")).lstrip("#") != order.order_name.lstrip("#")):
            raise ProviderProbeError("Printway chưa xác minh được ID và mã hiển thị đơn.")
        return _normalize(_rows(row, "trackings"), "trackingNumber", "carrierName")
    raise ProviderProbeError("Mã đơn nhà in không đúng định dạng.")


def _rows(row, key):
    values = row.get(key)
    if not isinstance(values, list) or not all(isinstance(value, dict) for value in values):
        raise ProviderProbeError("API trả cấu trúc tracking không hợp lệ.")
    return values


def _normalize(rows, number_key, carrier_key):
    shipments = {}
    for row in rows:
        number = row.get(number_key)
        if not isinstance(number, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,99}", number):
            continue
        carrier = row.get(carrier_key)
        if not isinstance(carrier, str) or not re.fullmatch(r"[A-Za-z0-9 _.-]{1,60}", carrier):
            carrier = "UNKNOWN"
        shipments[number] = {"number": number, "carrier": carrier}
    return list(shipments.values())


def register_tracking(provider, remote_id, order):
    shipments = read_tracking(provider, remote_id, order)
    observation, _ = ExternalProviderTracking.objects.get_or_create(
        provider=provider, remote_id=remote_id,
        defaults={"order": order, "shipments": shipments},
    )
    if observation.order_id != order.pk:
        raise ProviderProbeError("Mã nhà in đã liên kết với đơn khác.")
    return observation
