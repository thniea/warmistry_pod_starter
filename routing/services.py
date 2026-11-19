"""Transactional internal routing workflow.

Real-provider writes are intentionally NOT implemented. Simulation is strictly
restricted to synthetic DEMO-ROUTE-* orders with no Shopify ID. Do not infer
provider selection from marketing collections or item names.
"""
from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from pod.models import (
    AllocationDecision,
    CustomerOrder,
    EmailLog,
    FulfillmentOrder,
    FulfillmentOrderItem,
    OrderItem,
    ShipmentTracking,
    WorkshopCapability,
)
from .models import (
    ProviderDispatchAttempt,
    ProviderProductMapping,
    ProviderRoute,
    ProviderRouteEvent,
)


class RoutingError(Exception):
    """Safe error message suitable for an internal staff dashboard."""


def source_sku(item):
    """Use configured product SKU or Teeinblue fulfilled SKU from staging."""
    if item.product_id and item.product and item.product.sku:
        return item.product.sku.strip()
    if item.shopify_line_item_gid:
        from shopify_staging.models import ShopifyLineStaging
        line = ShopifyLineStaging.objects.filter(
            shopify_line_gid=item.shopify_line_item_gid
        ).first()
        if line and line.fulfilled_sku:
            return line.fulfilled_sku.strip()
    return ""


def eligible_mappings(item):
    """Only explicit verified physical mappings with workshop capability."""
    sku = source_sku(item)
    if not sku:
        return ProviderProductMapping.objects.none()
    return ProviderProductMapping.objects.filter(
        source_sku=sku,
        source_variant=item.variant_label or "",
        is_active=True,
        is_verified=True,
        provider__active=True,
        provider__workshopcapability__category_id=item.category_id,
    ).select_related("provider").distinct().order_by("provider__name")


def original_provider_for(item):
    mappings = list(eligible_mappings(item).filter(is_default=True)[:2])
    if len(mappings) == 1:
        return mappings[0].provider
    # 0 = not verified; 2 = conflicting defaults; never guess.
    return None


def safe_for_demo(order):
    return (
        order.order_number.startswith("DEMO-ROUTE-")
        and not order.shopify_order_gid
        and order.financial_status == "SIMULATED_PAID"
    )


@transaction.atomic
def simulate_dispatch_order(order_id, selection_by_item, staff, *, coursework=False):
    """Simulate change-provider, group by provider, track and email without I/O.

    Requires a complete mapping for every line in a dedicated synthetic order.
    Cannot produce any real provider/Shopify/email network calls.
    """
    order = CustomerOrder.objects.select_for_update().get(pk=order_id)
    if not (staff and staff.is_active and staff.is_staff):
        raise RoutingError("Chỉ nhân viên được phép xác nhận đổi nhà in.")
    if coursework != order.order_number.startswith("DEMO-ROUTE-UAT-"):
        raise RoutingError("Dùng đúng màn hình gửi cho loại đơn mô phỏng này.")
    if not safe_for_demo(order):
        raise RoutingError(
            "Chỉ đơn DEMO-ROUTE-* không liên kết Shopify được phép gửi mô phỏng. "
            "Đơn thật chỉ được xem trước, chưa có chức năng gửi API."
        )
    items = list(
        OrderItem.objects.filter(order=order)
        .select_related("product", "category")
        .order_by("pk")
    )
    if not items:
        raise RoutingError("Đơn chưa có dòng sản phẩm.")
    if set(selection_by_item) != {item.pk for item in items}:
        raise RoutingError("Phải chọn nhà in cho tất cả dòng trong đơn demo.")
    if order.fulfillments.exists() or FulfillmentOrderItem.objects.filter(
        item__order=order
    ).exists():
        raise RoutingError("Đơn đã có Fulfillment; không gửi lặp hoặc thay đổi khi chưa hủy.")
    if ProviderDispatchAttempt.objects.filter(order=order).exists():
        raise RoutingError("Đơn đã có lịch sử gửi; không gửi lại.")
    if ProviderRoute.objects.filter(
        item__order=order,
        status__in=(ProviderRoute.SIMULATED, ProviderRoute.SENT),
    ).exists():
        raise RoutingError("Một dòng trong đơn đã được gửi; cần kiểm tra trạng thái trước.")

    checked = []
    grouped = defaultdict(list)
    for item in items:
        mapping_id = selection_by_item[item.pk]
        mapping = eligible_mappings(item).filter(pk=mapping_id).first()
        if mapping is None:
            raise RoutingError(
                f"Dòng hàng #{item.pk} chưa có mapping được xác minh hoặc xưởng không đủ năng lực."
            )
        if not all((
            mapping.catalog_item_id.strip(),
            mapping.variant_id.strip(),
            mapping.print_area_key.strip(),
        )):
            raise RoutingError(f"Dòng #{item.pk} thiếu mã catalog/variant/vùng in.")
        design = getattr(item, "design", None)
        if not design or not design.confirmed or not design.file_valid or not design.file_url:
            raise RoutingError(
                f"Thiết kế dòng #{item.pk} chưa xác nhận hoặc chưa đạt điều kiện file."
            )
        if coursework:
            approval = item.allocation_decisions.order_by("-pk").first()
            if (not approval or approval.status != AllocationDecision.APPROVED
                or approval.approved_workshop_id != mapping.provider_id
                or not hasattr(item, "demo_artwork")
                or item.demo_artwork.approved_ref != design.file_url):
                raise RoutingError(f"Dòng #{item.pk} cần xác nhận thiết kế và duyệt xưởng.")
        defaults = list(
            eligible_mappings(item).filter(is_default=True).select_related("provider")[:2]
        )
        if coursework and len(defaults) == 0:
            defaults = [mapping]
        if len(defaults) != 1:
            raise RoutingError(
                f"Dòng #{item.pk} chưa có đúng một xưởng gốc đã xác minh từ Product Base."
            )
        original = defaults[0].provider
        checked.append((item, mapping, original))
        grouped[mapping.provider_id].append((item, mapping, original))

    when = timezone.now()
    for provider_id, group in grouped.items():
        selected_provider = group[0][1].provider
        fulfillment = FulfillmentOrder.objects.create(
            code=f"SIM-FUL-{order.pk}-{provider_id}",
            order=order,
            workshop=selected_provider,
            production_status="SIMULATED",
            sent_at=when,
        )
        ProviderDispatchAttempt.objects.create(
            order=order,
            provider=selected_provider,
            fulfillment=fulfillment,
            idempotency_key=f"DEMO:{order.pk}:{provider_id}",
            mode="SIMULATION",
            result="SIMULATED",
            external_reference="",
        )
        for item, mapping, original in group:
            allocation = AllocationDecision(
                item=item,
                proposed_workshop=original,
                approved_workshop=selected_provider,
                status=AllocationDecision.APPROVED,
                approved_by=staff,
                approved_at=when,
            )
            try:
                allocation.full_clean()
            except ValidationError as exc:
                raise RoutingError("Không thể phê duyệt do ràng buộc năng lực xưởng.") from exc
            allocation.save()
            rel = FulfillmentOrderItem(fulfillment=fulfillment, item=item)
            try:
                rel.full_clean()
            except ValidationError as exc:
                raise RoutingError("Không thể gộp dòng hàng theo các quy tắc Fulfillment.") from exc
            rel.save()
            route, _ = ProviderRoute.objects.get_or_create(item=item)
            route.original_provider = original
            route.selected_provider = selected_provider
            route.mapping = mapping
            route.status = ProviderRoute.SIMULATED
            route.decided_by = staff
            route.decided_at = when
            route.sent_at = when
            route.reason = (
                "Mô phỏng giữ nhà in gốc; không gửi API thật"
                if original.pk == selected_provider.pk
                else "Mô phỏng đổi nhà in; không gửi API thật"
            )
            route.save()
            ProviderRouteEvent.objects.create(
                route=route,
                event_type="SIMULATED_DISPATCH",
                description=(
                    f"{original.code} → {selected_provider.code}; "
                    f"item={mapping.catalog_item_id}, variant={mapping.variant_id}"
                ),
            )
        if coursework:
            continue  # Workshop supplies tracking after production.
        # Tracking is synthetic, not a real carrier-issued number.
        ShipmentTracking.objects.create(
            fulfillment=fulfillment,
            tracking_code=f"SIM-TRACK-{fulfillment.pk}",
            validation_status="Simulated_Not_Validated",
        )
        for item, _, _ in group:
            ProviderRouteEvent.objects.create(
                route=item.provider_route,
                event_type="SIMULATED_TRACKING",
                description="Chỉ có tracking giả. Không cập nhật Shopify hoặc gửi email.",
            )
        EmailLog.objects.create(
            order=order,
            fulfillment=fulfillment,
            recipient=order.customer_email,
            subject=f"[SIMULATION] Thông báo tracking cho {fulfillment.code}",
            result="Simulated",
            sent_at=None,
        )
    return {
        "order_number": order.order_number,
        "item_count": len(checked),
        "fulfillment_count": len(grouped),
        "provider_codes": [group[0][1].provider.code for group in grouped.values()],
    }
