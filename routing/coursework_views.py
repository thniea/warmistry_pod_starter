import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from functools import wraps
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from pod.models import CustomerOrder, EmailLog, FulfillmentOrder
from shopify_staging.models import ShopifyOrderStaging
from . import coursework as flow
from .coursework_email import notify
from .demo_intake import FIXTURE_PREFIX, fixture_status, import_fixture, stage
from .management.commands.seed_coursework import FIXTURES
from .services import RoutingError

def staff_only(view):
    @login_required(login_url="/routing/coursework/login/")
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not flow.staff_allowed(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapped


@staff_only
@require_http_methods(["GET", "POST"])
def dashboard(request):
    staging = ShopifyOrderStaging.objects.filter(shopify_order_gid__startswith=FIXTURE_PREFIX)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "refresh":
                payload = json.loads((FIXTURES / "coursework_ready.json").read_text(encoding="utf-8"))
                stage(payload, fixture=True)
                messages.success(request, "Đã đồng bộ fixture có file đến muộn.")
            elif action == "import":
                order = import_fixture(get_object_or_404(staging, pk=request.POST.get("stage_id")))
                return redirect("routing:coursework_order", order_id=order.pk)
            else:
                raise RoutingError("Thao tác không hợp lệ.")
        except (RoutingError, IntegrityError) as exc:
            messages.error(request, str(exc) if isinstance(exc, RoutingError) else "Dữ liệu xung đột.")
        return redirect("routing:coursework")
    orders = flow.demo_orders()
    query = request.GET.get("q", "").strip()[:60]
    imported = CustomerOrder.objects.exclude(shopify_order_gid__isnull=True).exclude(shopify_order_gid="")
    shopify_rows = ShopifyOrderStaging.objects.filter(shopify_order_gid__startswith="gid://shopify/Order/")
    if query:
        imported = imported.filter(order_number__icontains=query)
        shopify_rows = shopify_rows.filter(order_name__icontains=query)
    rows = staging.filter(order_name__icontains=query) if query else staging
    return render(request, "routing/coursework.html", {
        "shopify_rows": shopify_rows.order_by("-pk")[:30],
        "imported_orders": imported.order_by("-pk")[:30],
        "active_fulfillments": FulfillmentOrder.objects.filter(order__in=orders).exclude(
            production_status="SIM_SHIPPED",
        ).count(),
        "staging": [(row, fixture_status(row)) for row in rows],
        "orders": orders.filter(order_number__icontains=query) if query else orders,
        "order_count": orders.count(),
        "waiting": sum(fixture_status(row) == "WAITING_DESIGN" for row in staging),
        "closed": orders.filter(order_status="SIM_CLOSED").count(),
    })


@staff_only
@require_http_methods(["GET"])
def imported_order(request, order_id):
    imported = CustomerOrder.objects.exclude(shopify_order_gid__isnull=True).exclude(shopify_order_gid="")
    order = get_object_or_404(imported, pk=order_id)
    source = ShopifyOrderStaging.objects.filter(shopify_order_gid=order.shopify_order_gid).first()
    source_lines = {line.shopify_line_gid: line for line in source.lines.all()} if source else {}
    items = [(item, source_lines.get(item.shopify_line_item_gid)) for item in order.items.select_related("design")]
    return render(request, "routing/coursework_imported.html", {"order": order, "source": source, "items": items})


@staff_only
@require_http_methods(["GET", "POST"])
def order_detail(request, order_id):
    order = get_object_or_404(flow.demo_orders(), pk=order_id)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "dispatch":
                flow.dispatch(order_id, request.user)
            elif action == "retry_email":
                log = get_object_or_404(EmailLog, order=order, pk=request.POST.get("log_id"), result__in=("Failed", "Blocked", "Queued"))
                notify(log.pk)
            elif action == "close":
                flow.close_order(order_id, request.user)
            else:
                item = get_object_or_404(order.items, pk=request.POST.get("item_id"))
                flow.review(order_id, item.pk, action, request.user,
                            request.POST.get("mapping", ""), request.POST.get("reason", ""))
            messages.success(request, "Đã cập nhật đơn mô phỏng.")
        except (RoutingError, IntegrityError) as exc:
            messages.error(request, str(exc) if isinstance(exc, RoutingError) else "Dữ liệu xung đột.")
        return redirect("routing:coursework_order", order_id=order_id)
    return render(request, "routing/coursework.html", {
        "order": order,
        "items": [(item, flow.choices(item).order_by("-is_default", "provider__code"),
                   item.allocation_decisions.order_by("-pk").first()) for item in order.items.all()],
        "email_logs": EmailLog.objects.filter(order=order),
    })


@login_required(login_url="/routing/coursework/login/")
@require_http_methods(["GET", "POST"])
def portal(request, fulfillment_id=None):
    if request.user.is_staff or not request.user.groups.filter(name__in=[
        flow.GROUP_PREFIX + code for code in flow.WORKSHOPS
    ]).count() == 1:
        raise PermissionDenied
    queue = flow.workshop_orders(request.user)
    if fulfillment_id is None and request.method == "POST":
        raise Http404
    fulfillment = get_object_or_404(queue, pk=fulfillment_id) if fulfillment_id is not None else None
    if request.method == "POST":
        try:
            flow.advance(fulfillment_id, request.POST.get("action"), request.user, request.POST.get("tracking", ""))
        except (RoutingError, IntegrityError) as exc:
            messages.error(request, str(exc) if isinstance(exc, RoutingError) else "Dữ liệu xung đột.")
        return redirect("routing:coursework_workshop_order", fulfillment_id=fulfillment_id)
    next_step = flow.TRANSITIONS.get(fulfillment.production_status) if fulfillment else None
    return render(request, "routing/coursework.html", {
        "portal": True, "queue": queue, "fulfillment": fulfillment, "next_step": next_step,
    })


@login_required(login_url="/routing/coursework/login/")
def artwork(request, item_id):
    orders = flow.demo_orders()
    if not flow.staff_allowed(request.user):
        orders = orders.filter(
            items__pk=item_id, items__fulfillment_link__fulfillment__in=flow.workshop_orders(request.user),
        )
    from pod.models import OrderItem
    item = get_object_or_404(OrderItem, order__in=orders, pk=item_id, demo_artwork__isnull=False)
    if not flow.artwork_ok(item):
        raise Http404("File mô phỏng không hợp lệ.")
    return FileResponse(flow.demo_image(item), content_type="image/png", filename=f"demo-{item_id}.png")


@login_required(login_url="/routing/coursework/login/")
def entry(request):
    return redirect("routing:coursework" if flow.staff_allowed(request.user) else "routing:coursework_workshop")
