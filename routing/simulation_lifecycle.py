"""Transactional *synthetic-only* fulfillment lifecycle.

Never call external provider, Shopify, email or tracking services. Only
existing FulfillmentOrders issued by simulated_dispatch_order may advance.
Do not interpret local statuses as provider-reported production progress.
"""
from django.db import transaction
from pod.models import FulfillmentOrder
from .models import ProviderDispatchAttempt, ProviderRoute, ProviderRouteEvent
from .services import RoutingError, safe_for_demo

TRANSITIONS = {
    "SIMULATED": {"ACCEPT": "SIM_ACCEPTED", "CANCEL": "SIM_CANCELLED"},
    "SIM_ACCEPTED": {"START_PRODUCTION": "SIM_PRODUCING", "CANCEL": "SIM_CANCELLED"},
    "SIM_PRODUCING": {"MARK_SHIPPED": "SIM_SHIPPED"},
    "SIM_SHIPPED": {},
    "SIM_CANCELLED": {},
}

EVENT_DESCRIPTIONS = {
    "ACCEPT": "Xưởng demo đã nhận yêu cầu (không có API thật)",
    "START_PRODUCTION": "Đang sản xuất demo (không có quy trình xưởng thật)",
    "MARK_SHIPPED": "Đã xuất xưởng demo (không phải vận đơn thật)",
    "CANCEL": "Hủy mô phỏng (KHÔNG hủy đơn tại nhà in thật)",
}


def available_demo_events(status):
    return [
        {"code": code, "label": EVENT_DESCRIPTIONS[code]}
        for code in TRANSITIONS.get(status, {})
    ]


@transaction.atomic
def advance_demo_fulfillment(fulfillment_id, event, staff):
    """Apply one allowed state transition; concurrent or repeated transitions block."""
    if staff is None or not staff.is_active or not staff.is_staff:
        raise RoutingError("Chỉ nhân viên được quyền xử lý Fulfillment mô phỏng.")
    if not isinstance(event, str) or event not in EVENT_DESCRIPTIONS:
        raise RoutingError("Sự kiện mô phỏng không được hỗ trợ.")
    try:
        fulfillment = (
            FulfillmentOrder.objects.select_for_update()
            .select_related("order", "workshop")
            .get(pk=fulfillment_id)
        )
    except (FulfillmentOrder.DoesNotExist, ValueError, TypeError) as exc:
        raise RoutingError("Không tìm thấy Fulfillment mô phỏng.") from exc

    if (not safe_for_demo(fulfillment.order)
        or not fulfillment.code.startswith("SIM-FUL-")
        or not ProviderDispatchAttempt.objects.filter(
            fulfillment=fulfillment, mode="SIMULATION", result="SIMULATED"
        ).exists()
    ):
        raise RoutingError("Chặn Fulfillment thật/Shopify hoặc thiếu lịch sử mô phỏng.")
    target = TRANSITIONS.get(fulfillment.production_status, {}).get(event)
    if target is None:
        raise RoutingError(
            "Chuyển trạng thái không hợp lệ hoặc bị trùng; "
            "không ghi thêm sự kiện và không gọi API."
        )
    routes = list(
        ProviderRoute.objects.filter(
            item__fulfillment_link__fulfillment=fulfillment,
            selected_provider=fulfillment.workshop,
            status=ProviderRoute.SIMULATED,
        ).order_by("pk")
    )
    if not routes or len(routes) != fulfillment.lines.count():
        raise RoutingError("Fulfillment demo không khớp danh sách dòng đã điều phối.")
    if event == "MARK_SHIPPED":
        try:
            shipment = fulfillment.shipment
        except Exception as exc:
            raise RoutingError("Demo chưa có tracking giả để mô phỏng xuất xưởng.") from exc
        if not shipment.tracking_code.startswith("SIM-TRACK-"):
            raise RoutingError("Tracking không phải dữ liệu giả; không cập nhật.")
        shipment.validation_status = "Simulated_Shipped"
        shipment.save(update_fields=["validation_status", "updated_at"])
    fulfillment.production_status = target
    fulfillment.save(update_fields=["production_status"])
    for route in routes:
        ProviderRouteEvent.objects.create(
            route=route,
            event_type="SIMULATED_" + event,
            description=EVENT_DESCRIPTIONS[event],
        )
    return {
        "fulfillment_code": fulfillment.code,
        "previous": next(
            (status for status, options in TRANSITIONS.items()
             if options.get(event) == target and status != target
             and status != "SIM_PRODUCING" or False), ""
        ),
        "status": target,
        "event": event,
        "event_count": len(routes),
        "external_write": False,
    }
