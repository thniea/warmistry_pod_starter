"""Staff-only dashboard. No real Shopify/provider writes from this UI."""
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme

from pod.models import CustomerOrder
from shopify_staging.models import ShopifyOrderStaging
from .real_order_preflight import check_order_readiness
from .services import (
    RoutingError,
    eligible_mappings,
    original_provider_for,
    safe_for_demo,
    simulate_dispatch_order,
)


@staff_member_required
def dashboard(request):
    orders = list(
        CustomerOrder.objects.order_by("-created_at").prefetch_related(
            "items", "fulfillments"
        )[:75]
    )
    return render(request, "routing/dashboard.html", {
        "orders": orders,
        "staging_orders": ShopifyOrderStaging.objects.order_by("-last_synced_at")[:50],
    })


@staff_member_required
def order_route(request, order_id):
    order = get_object_or_404(
        CustomerOrder.objects.prefetch_related("items", "fulfillments"),
        pk=order_id,
    )
    items = list(order.items.select_related("product", "category").order_by("id"))
    if request.method == "POST":
        if not safe_for_demo(order):
            messages.error(
                request,
                "Đơn Shopify thật hiện chỉ được xem. Chưa hỗ trợ gửi API thật."
            )
            return redirect("routing:order", order_id=order.pk)
        try:
            selections = {}
            for item in items:
                raw = request.POST.get(f"mapping_{item.pk}", "")
                if not raw.isdecimal():
                    raise RoutingError(f"Vui lòng chọn mapping cho dòng #{item.pk}.")
                selections[item.pk] = int(raw)
            result = simulate_dispatch_order(order.pk, selections, request.user)
        except RoutingError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                f"Đã gửi MÔ PHỎNG {result['item_count']} dòng thành "
                f"{result['fulfillment_count']} Fulfillment Orders. "
                "Tracking và email chỉ là bản ghi thử, KHÔNG gửi thật."
            )
        return redirect("routing:order", order_id=order.pk)

    lines = []
    for item in items:
        mappings = list(eligible_mappings(item))
        default = original_provider_for(item)
        lines.append({
            "item": item,
            "mappings": mappings,
            "default": default,
            "selected_id": next(
                (m.pk for m in mappings if m.is_default), None
            ),
        })
    return render(request, "routing/order.html", {
        "order": order,
        "lines": lines,
        "is_demo": safe_for_demo(order),
        "fulfillments": list(order.fulfillments.select_related("workshop")),
        "live_reviews": [] if safe_for_demo(order) else [
            {
                "provider": name,
                "review": check_order_readiness(order, name),
            }
            for name in ("PRINTIFY", "DREAMSHIP", "PRINTWAY")
        ],
    })
