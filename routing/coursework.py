"""Coursework workflow using existing POD, allocation and fulfillment records."""
from io import BytesIO
import re

from PIL import Image, ImageDraw
from django.db import transaction
from django.utils import timezone

from pod.models import AllocationDecision, CustomerOrder, EmailLog, FulfillmentOrder, ShipmentTracking
from .coursework_email import notify
from .demo_intake import DEMO_ORDER_PREFIX
from .models import ProviderRoute, ProviderRouteEvent
from .services import RoutingError, eligible_mappings, simulate_dispatch_order

WORKSHOPS = tuple(f"UAT-XUONG-{letter}" for letter in "ABCDE")
GROUP_PREFIX = "workshop:"
TRACKING = re.compile(r"\ASIM-[A-Z0-9-]{4,32}\Z")
TRANSITIONS = {
    "SIMULATED": ("ACCEPT", "SIM_ACCEPTED"),
    "SIM_ACCEPTED": ("PRODUCE", "SIM_PRODUCING"),
    "SIM_PRODUCING": ("COMPLETE", "SIM_PRODUCED"),
    "SIM_PRODUCED": ("SHIP", "SIM_SHIPPED"),
}


def staff_allowed(user):
    return user.is_authenticated and user.is_active and user.is_staff


def demo_orders():
    return CustomerOrder.objects.filter(
        order_number__startswith=DEMO_ORDER_PREFIX, shopify_order_gid__isnull=True,
        financial_status="SIMULATED_PAID",
    )


def workshop_orders(user):
    codes = [code for code in WORKSHOPS if user.groups.filter(name=GROUP_PREFIX + code).exists()]
    if len(codes) != 1 or not user.is_active or user.is_staff:
        return FulfillmentOrder.objects.none()
    return FulfillmentOrder.objects.filter(
        order__in=demo_orders(), workshop__code=codes[0],
        dispatch_attempts__mode="SIMULATION", dispatch_attempts__result="SIMULATED",
    ).distinct()


def choices(item):
    return eligible_mappings(item).filter(provider__code__in=WORKSHOPS)


def expected_ref(line):
    return "/fixture-artwork/" + line.shopify_line_gid.rsplit(":", 1)[-1] + ".png"


def artwork_ok(item):
    link = item.demo_artwork
    return (
        item.design.file_url == link.source_line.design_url == expected_ref(link.source_line)
        and link.customization_id == link.source_line.customization_id
        and link.source_line.shopify_sku == item.product.sku
        and link.customization_id.endswith("-" + link.source_line.shopify_line_gid.rsplit(":", 1)[-1])
    )


def demo_image(item):
    image = Image.new("RGB", (600, 400), "#efe6d9")
    draw = ImageDraw.Draw(image)
    draw.rectangle((48, 48, 552, 352), outline="#284842", width=4)
    draw.text((76, 126), "WARMISTRY / SIMULATED ARTWORK", fill="#284842", font_size=22)
    draw.text((76, 202), item.demo_artwork.customization_id, fill="#284842", font_size=27)
    draw.text((76, 255), item.product.sku, fill="#284842", font_size=18)
    output = BytesIO()
    image.save(output, format="PNG")
    output.seek(0)
    return output


def audit(item, action, user, detail):
    route, _ = ProviderRoute.objects.get_or_create(item=item)
    ProviderRouteEvent.objects.create(
        route=route, event_type=action,
        description=f"User #{user.pk} | {detail}"[:300],
    )


@transaction.atomic
def review(order_id, item_id, action, user, mapping_id="", reason=""):
    if not staff_allowed(user):
        raise RoutingError("Chỉ Staff được duyệt đơn.")
    order = demo_orders().select_for_update().get(pk=order_id)
    item = order.items.get(pk=item_id)
    if order.fulfillments.exists():
        raise RoutingError("Đơn đã gửi. Phân bổ bị khóa để giữ lịch sử và tránh gửi lặp.")
    if action == "approve_file":
        if not artwork_ok(item):
            raise RoutingError("File mô phỏng thiếu hoặc không khớp dòng Shopify.")
        design = item.design
        design.confirmed = design.file_valid = True
        design.save(update_fields=["confirmed", "file_valid"])
        link = item.demo_artwork
        link.approved_ref = design.file_url
        link.save(update_fields=["approved_ref"])
        audit(item, "DEMO_ARTWORK_APPROVED", user, f"File: {design.file_url}")
        return
    if action != "approve_workshop" or not str(mapping_id).isdigit():
        raise RoutingError("Chọn xưởng hợp lệ.")
    if not (artwork_ok(item) and item.design.file_valid and item.design.confirmed):
        raise RoutingError("Cần xác nhận file trước khi duyệt xưởng.")
    available = choices(item)
    mapping = available.filter(pk=mapping_id).first()
    if not mapping:
        raise RoutingError("SKU chưa map hoặc xưởng không Active/không hỗ trợ loại hàng.")
    suggestion = available.order_by("-is_default", "provider__code").first()
    previous = item.allocation_decisions.order_by("-pk").first()
    prior_id = previous.approved_workshop_id if previous else suggestion.provider_id
    reason = reason.strip()[:180]
    if prior_id != mapping.provider_id and not reason:
        raise RoutingError("Nhập lý do đổi xưởng.")
    AllocationDecision.objects.create(
        item=item, proposed_workshop=suggestion.provider, approved_workshop=mapping.provider,
        status=AllocationDecision.APPROVED, approved_by=user, approved_at=timezone.now(),
    )
    audit(item, "DEMO_WORKSHOP_APPROVED", user, f"{prior_id} → {mapping.provider.code} | {reason}")


@transaction.atomic
def dispatch(order_id, user):
    if not staff_allowed(user):
        raise RoutingError("Chỉ Staff được gửi đơn.")
    order = demo_orders().select_for_update().get(pk=order_id)
    if not all((order.customer_name, order.customer_email, order.shipping_address)):
        raise RoutingError("Thiếu thông tin khách demo.")
    selections = {}
    for item in order.items.all():
        approval = item.allocation_decisions.order_by("-pk").first()
        if not approval or not artwork_ok(item):
            raise RoutingError("Mỗi dòng cần có file đúng và xưởng đã duyệt.")
        mapping = choices(item).filter(provider_id=approval.approved_workshop_id).first()
        if not mapping:
            raise RoutingError("Xưởng đã duyệt hiện không đủ điều kiện.")
        selections[item.pk] = mapping.pk
    result = simulate_dispatch_order(order.pk, selections, user, coursework=True)
    order.order_status = "SIM_DISPATCHED"
    order.save(update_fields=["order_status"])
    return result


@transaction.atomic
def advance(fulfillment_id, action, user, tracking=""):
    visible = workshop_orders(user)
    if not visible.filter(pk=fulfillment_id).exists():
        raise RoutingError("Fulfillment không thuộc xưởng của tài khoản.")
    current = FulfillmentOrder.objects.select_for_update().get(pk=fulfillment_id)
    previous = current.production_status
    expected, target = TRANSITIONS.get(previous, (None, None))
    if expected != action or not expected:
        raise RoutingError("Thao tác không phù hợp với trạng thái hiện tại.")
    if action == "SHIP":
        tracking = tracking.strip().upper()
        if not TRACKING.fullmatch(tracking):
            raise RoutingError("Mã tracking demo phải bắt đầu SIM- và có 4–32 ký tự hợp lệ sau tiền tố.")
        # Serialize sibling shipments so one tracking code cannot be reused in the order.
        demo_orders().select_for_update().get(pk=current.order_id)
        if ShipmentTracking.objects.filter(fulfillment__order_id=current.order_id, tracking_code=tracking).exists():
            raise RoutingError("Mã tracking đã được dùng trong đơn này.")
        ShipmentTracking.objects.create(
            fulfillment=current, tracking_code=tracking, validation_status="Simulated_Valid",
        )
        log = EmailLog.objects.create(
            fulfillment=current, order=current.order, recipient=current.order.customer_email,
            subject=f"[MÔ PHỎNG] Tracking {tracking}", result="Queued",
        )
        transaction.on_commit(lambda: notify(log.pk), robust=True)
    current.production_status = target
    current.save(update_fields=["production_status"])
    for link in current.lines.select_related("item"):
        audit(link.item, "DEMO_" + action, user, f"{previous} → {target}" + (f" | {tracking}" if action == "SHIP" else ""))


@transaction.atomic
def close_order(order_id, user):
    if not staff_allowed(user):
        raise RoutingError("Chỉ Staff được đóng đơn.")
    order = demo_orders().select_for_update().get(pk=order_id)
    if not order.fulfillments.exists() or order.fulfillments.exclude(production_status="SIM_SHIPPED").exists():
        raise RoutingError("Chỉ đóng đơn khi tất cả xưởng có tracking.")
    if order.order_status != "SIM_CLOSED":
        order.order_status = "SIM_CLOSED"
        order.save(update_fields=["order_status"])
        for item in order.items.all():
            audit(item, "DEMO_CLOSED", user, "Đã đóng đơn mô phỏng")
