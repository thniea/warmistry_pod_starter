"""Synthetic provider-neutral preview. NO provider API calls or customer data.

This schema is NOT valid provider Order Create JSON. Restrict all data to
DEMO-ROUTE-* synthetic CustomerOrders without Shopify IDs.
"""
from collections import defaultdict
from pod.models import OrderItem
from .services import eligible_mappings, safe_for_demo, source_sku, RoutingError


def demo_default_selections(order):
    if not safe_for_demo(order):
        raise RoutingError("Chỉ xem trước đơn DEMO-ROUTE-* không có Shopify ID.")
    items = list(OrderItem.objects.filter(order=order).order_by("pk"))
    if not items:
        raise RoutingError("Đơn demo chưa có dòng sản phẩm.")
    choices = {}
    for item in items:
        available = list(eligible_mappings(item).filter(
            provider__code="DREAMSHIP"
        )[:2])
        if len(available) != 1:
            raise RoutingError("Dòng demo chưa có đúng một mapping Dreamship hợp lệ.")
        choices[item.pk] = available[0].pk
    return choices


def build_demo_payload_preview(order, selection_by_item):
    """Read-only, repeatable, and excludes all PII and live artwork URLs."""
    if not safe_for_demo(order):
        raise RoutingError("Chặn đơn thật/Shopify. Chỉ preview DEMO-ROUTE-*.")
    items = list(OrderItem.objects.filter(order=order).select_related(
        "product", "category"
    ).order_by("pk"))
    if not items:
        raise RoutingError("Đơn demo chưa có dòng sản phẩm.")
    if set(selection_by_item) != {item.pk for item in items}:
        raise RoutingError("Phải chọn đúng một mapping cho tất cả dòng demo.")
    grouped = defaultdict(list)
    for item in items:
        mapping = eligible_mappings(item).filter(
            pk=selection_by_item[item.pk]
        ).first()
        if mapping is None:
            raise RoutingError("Mapping chưa xác minh/kích hoạt hoặc xưởng thiếu năng lực.")
        if not all((
            mapping.catalog_item_id.strip(),
            mapping.variant_id.strip(),
            mapping.print_area_key.strip(),
        )):
            raise RoutingError("Mapping thiếu catalog, variant hoặc print area.")
        if mapping.provider.code == "PRINTIFY":
            provider_id = mapping.print_provider_id.strip()
            if not (provider_id.isascii() and provider_id.isdecimal()
                    and int(provider_id) > 0):
                raise RoutingError("Mapping Printify thiếu Print Provider ID.")
        design = getattr(item, "design", None)
        if not design or not (
            design.confirmed and design.file_valid and design.file_url
        ):
            raise RoutingError("Thiết kế dòng demo chưa đạt điều kiện mô phỏng.")
        defaults = list(eligible_mappings(item).filter(is_default=True)[:2])
        if len(defaults) != 1:
            raise RoutingError("Chưa xác minh duy nhất một nhà in gốc cho dòng demo.")
        original = defaults[0]
        # ORIGINAL is a valid route: do not force a change of provider.
        # A verified mapping and print file are still required for demo.
        if item.quantity < 1:
            raise RoutingError("Số lượng dòng demo không hợp lệ.")
        grouped[mapping.provider.code].append({
            "source_sku": source_sku(item),
            "source_variant": item.variant_label or "",
            "quantity": item.quantity,
            "original_provider": original.provider.code,
            "routing_mode": (
                "ORIGINAL" if original.provider_id == mapping.provider_id
                else "OVERRIDE"
            ),
            "catalog_item_id": mapping.catalog_item_id,
            "provider_variant_id": mapping.variant_id,
            "print_provider_id": (
                mapping.print_provider_id if mapping.provider.code == "PRINTIFY"
                else None
            ),
            "print_area_key": mapping.print_area_key,
            "artwork": "OMITTED_SYNTHETIC_ARTWORK_NOT_PROVIDER_READY",
        })
    return {
        "schema": "warmistry.internal.dry_run.v1",
        "mode": "SYNTHETIC_PREVIEW_ONLY",
        "provider_order_schema": False,
        "dispatch_authorized": False,
        "has_live_recipient": False,
        "has_artwork_file": False,
        "order_reference": order.order_number,
        "previously_simulated": order.fulfillments.exists(),
        "warning": (
            "NOI BO MINH HOA. KHONG PHAI API JSON NHA IN. "
            "KHONG GUI SAN XUAT, FILE IN HAY DIA CHI."
        ),
        "recipient": "OMITTED_NO_SHIPPING_ADDRESS",
        "groups": [{
            "provider": code,
            "reference": "SYNTHETIC:" + order.order_number + ":" + code,
            "items": grouped[code],
        } for code in sorted(grouped)],
    }
