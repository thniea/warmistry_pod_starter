"""Staff-only dashboard. No real Shopify/provider writes from this UI."""
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import get_object_or_404, redirect, render
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.core.cache import cache
from django.utils import timezone
from datetime import timedelta
import os
from django.views.decorators.http import require_GET, require_POST
from shopify_staging.snapshot_service import read_and_save_snapshot
from shopify_staging.fulfillment_api import ShopifyFulfillmentReadError, check_granted_fulfillment_scopes
from .dashboard_sync import sync_latest, refresh_pending
import json
from .dry_run_payload import build_demo_payload_preview, demo_default_selections
from .provider_adapters import build_provider_contract_previews
from .simulation_lifecycle import advance_demo_fulfillment, available_demo_events
from .models import ProviderRouteEvent
from django.utils.http import url_has_allowed_host_and_scheme

from pod.models import CustomerOrder
from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging
from .models import ProviderManualVerification, PilotDispatchIntent, PilotDispatchReservation, TeeinblueOrderReconciliation
from .manual_review import record_verification, ProviderManualReviewError
from .shopify_mapping_preview import preview_staged_order
from .artwork_routing_review import build_artwork_routing_review
from .production_readiness import build_production_readiness
from .connection_center import connection_status, run_readonly_probe
from .provider_api import ProviderProbeError
from .provider_tracking import register_tracking
from .dreamship_dispatch import dreamship_live_enabled, send_dreamship
from .teeinblue_seller import search_orders_by_display_name
from .product_base_diagnostics import inspect_staging_product_base
from .printify_order_observation import observe_printify_order
from .models import DreamshipDispatch, ExternalProviderTracking, PrintifyPilotSubmission
from .printify_pilot_production import (
    live_enabled, prepare_pilot, approve_pilot, create_pilot_order,
    reconcile_pilot, send_pilot_to_production,
)
from .teeinblue_artwork_sync import sync_artwork, stored_artwork_report
from .teeinblue_readonly import TeeinblueReadError
from .teeinblue_reconciliation import (
    TeeinblueReconcileError, preview_teeinblue_order,
)
from .pilot_control import (
    PilotGateError, request_pilot_review, review_pilot_offline,
    reserve_pilot_offline, revoke_pilot, pilot_status,
)
from .staging_routing import (
    record_teeinblue_assigned_provider, save_staging_routing_draft,
    evaluate_staging_routing_line, StagingRoutingError,
)
from .artwork_file_checks import ArtworkCheckForm, inspect_uploaded_artwork, ArtworkInspectionError
from .automatic_artwork import AutoArtworkError, line_context, run_preflight
from .routing_decision_engine import build_all_provider_decisions
from .mapping_matrix import build_mapping_matrix
from .mapping_quality import build_mapping_quality
from .audit import build_batch_audit, write_batch_csv
from .operations import build_operations_dashboard, write_operations_csv
from .real_order_preflight import check_order_readiness
from .services import (
    RoutingError,
    eligible_mappings,
    original_provider_for,
    safe_for_demo,
    simulate_dispatch_order,
)


@staff_member_required
@require_GET
def dashboard(request):
    """Operations work queue built from locally synced data; read-only."""
    overview = build_operations_dashboard(request.GET)
    # Preserve legacy context expected by existing review queue consumers.
    # PAID/UNFULFILLED is only a *candidate* for manual checking, never Send.
    review_candidates = ShopifyOrderStaging.objects.filter(
        financial_status="PAID",
        fulfillment_status="UNFULFILLED",
    ).order_by("-last_synced_at", "-pk")[:50]
    return render(request, "routing/dashboard.html", {
        "overview": overview,
        "review_candidates": review_candidates,
        "orders": CustomerOrder.objects.order_by("-created_at")[:75],
        "staging_orders": ShopifyOrderStaging.objects.order_by(
            "-last_synced_at", "-pk"
        )[:50],
    })


@staff_member_required
@require_GET
def operations_csv(request):
    """Export only the filtered CURRENT PAGE, never real customer information."""
    data = build_operations_dashboard(request.GET)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        'attachment; filename="warmistry_operations_current_page.csv"'
    )
    write_operations_csv(data, response)
    return response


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


@staff_member_required
def staging_order_review(request, order_id):
    """Display Shopify-only status + append signed staff verification per line.

    Explicit Product Base/Printify GET probes and local evidence only.
    No Shopify writes, no provider API send.
    """
    order = get_object_or_404(
        ShopifyOrderStaging.objects.prefetch_related("lines"),
        pk=order_id,
    )
    product_base_report = None
    printify_result = None
    integration_error = ""
    action = request.POST.get("integration_action", "") if request.method == "POST" else ""
    if action:
        try:
            if action == "product_base":
                product_base_report = inspect_staging_product_base(
                    order, os.getenv("SHOPIFY_SHOP", "").strip()
                )
            elif action == "link_provider_tracking":
                register_tracking(
                    request.POST.get("tracking_provider", ""),
                    request.POST.get("tracking_remote_id", "").strip(),
                    order,
                )
                messages.success(request, "Đã liên kết đơn nhà in để tự cập nhật tracking.")
                return redirect("routing:staging_review", order_id=order.pk)
            elif action in ("printify_preview", "printify_save"):
                if action == "printify_save" and request.POST.get("confirm_observation") != "yes":
                    raise ProviderProbeError("Cần xác nhận lưu bằng chứng Printify.")
                printify_result = observe_printify_order(
                    order=order, shop_id=request.POST.get("printify_shop_id", ""),
                    provider_order_id=request.POST.get("printify_order_id", ""),
                    actor=request.user, persist=action == "printify_save",
                )
            else:
                raise ProviderProbeError("Thao tác tích hợp không hợp lệ.")
        except (ProviderProbeError, TeeinblueReadError, TeeinblueReconcileError) as exc:
            integration_error = str(exc)
    elif request.method == "POST":
        raw_id = request.POST.get("line_id", "")
        if not raw_id.isdecimal():
            messages.error(request, "Chọn một dòng sản phẩm hợp lệ.")
            return redirect("routing:staging_review", order_id=order.pk)
        line = order.lines.filter(pk=int(raw_id)).first()
        if line is None:
            messages.error(request, "Dòng sản phẩm không thuộc đơn đang xem.")
            return redirect("routing:staging_review", order_id=order.pk)
        try:
            record_verification(
                line=line,
                original_provider=request.POST.get("original_provider", ""),
                requested_provider=request.POST.get("requested_provider", ""),
                source_state=request.POST.get("source_state", ""),
                evidence_reference=request.POST.get("evidence_reference", ""),
                reviewer=request.user,
                explicit_confirmation=request.POST.get("confirmed") == "on",
            )
        except ProviderManualReviewError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "Đã lưu nhật ký nhân viên đối chiếu nhà in gốc. "
                "CHƯA gửi đơn nào tới nhà in."
            )
        return redirect("routing:staging_review", order_id=order.pk)
    lines = []
    for item in order.lines.all().order_by("pk"):
        lines.append({
            "line": item,
            "verification": item.manual_verifications.select_related(
                "verified_by"
            ).first(),
        })
    snapshot = getattr(order, "fulfillment_snapshot", None)
    return render(request, "routing/staging_review.html", {
        "external_tracking": ExternalProviderTracking.objects.filter(order=order).order_by("provider", "pk"),
        "order": order,
        "snapshot": snapshot,
        "lines": lines,
        "providers": ProviderManualVerification.PROVIDER_CHOICES,
        "source_states": ProviderManualVerification.SOURCE_STATE_CHOICES,
        "route_preview": preview_staged_order(order),
        "product_base_report": product_base_report,
        "printify_result": printify_result,
        "integration_error": integration_error,
        "printify_observations": order.printify_observations.all(),
    })


@staff_member_required
def mapping_matrix(request):
    """Read-only cross-order mapping coverage, no Shopify/provider API calls."""
    matrix = build_mapping_matrix(max_lines=500)
    return render(request, "routing/mapping_matrix.html", {
        "matrix": matrix,
        "quality": build_mapping_quality(matrix=matrix),
    })

@staff_member_required
def batch_audit(request):
    """View/export the local staging audit; zero provider/Shopify API calls."""
    report = build_batch_audit(limit=100)
    if request.GET.get("format") == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="warmistry_routing_audit.csv"'
        write_batch_csv(report, response)
        return response
    return render(request, "routing/audit.html", {"report": report})


@staff_member_required
@require_GET
def demo_payload(request):
    """Synthetic-only read-only preview; no real order/Shopify/provider writes."""
    order = CustomerOrder.objects.filter(order_number="DEMO-ROUTE-001").first()
    error = ""
    preview = None
    preview_json = ""
    if order is None:
        error = "Chưa có DEMO-ROUTE-001 trong SQLite."
    else:
        try:
            preview = build_demo_payload_preview(
                order, demo_default_selections(order)
            )
            preview_json = json.dumps(preview, ensure_ascii=False, indent=2)
        except RoutingError as exc:
            error = str(exc)
    return render(request, "routing/demo_payload.html", {
        "preview": preview, "preview_json": preview_json, "error": error,
    })


@staff_member_required
@require_GET
def adapter_preview(request):
    """Offline provider schema comparison; never an actual Send action."""
    order = CustomerOrder.objects.filter(order_number="DEMO-ROUTE-001").first()
    report = None
    error = ""
    if order is None:
        error = "Chưa có đơn DEMO-ROUTE-001 trong SQLite."
    else:
        try:
            neutral = build_demo_payload_preview(order, demo_default_selections(order))
            report = build_provider_contract_previews(neutral)
            for entry in report["providers"]:
                if entry["request_shape"] is not None:
                    entry["pretty_json"] = json.dumps(
                        entry["request_shape"], ensure_ascii=False, indent=2
                    )
        except RoutingError as exc:
            error = str(exc)
    return render(request, "routing/adapter_preview.html", {
        "report": report, "error": error,
    })


@staff_member_required
def demo_lifecycle(request):
    """Staff-only, database-only lifecycle of an existing synthetic fulfillment."""
    order = CustomerOrder.objects.filter(order_number="DEMO-ROUTE-001").first()
    error = ""
    if order is None:
        error = "Chưa có đơn DEMO-ROUTE-001 trong SQLite."
    if request.method == "POST":
        raw_id = request.POST.get("fulfillment_id", "")
        event = request.POST.get("event", "")
        if not order or not raw_id.isdecimal():
            messages.error(request, "Chưa có Fulfillment demo hợp lệ.")
        elif not order.fulfillments.filter(pk=int(raw_id)).exists():
            messages.error(request, "Không thể cập nhật Fulfillment ngoài đơn demo.")
        else:
            try:
                output = advance_demo_fulfillment(
                    int(raw_id), event, request.user
                )
            except RoutingError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(
                    request, "Đã cập nhật TRẠNG THÁI GIẢ: "
                    + output["previous"] + " → " + output["status"]
                    + ". Không có API gửi thật."
                )
        return redirect("routing:demo_lifecycle")
    cards = []
    if order is not None:
        for fulfillment in order.fulfillments.select_related("workshop").all():
            shipment = getattr(fulfillment, "shipment", None)
            events = list(ProviderRouteEvent.objects.filter(
                route__item__fulfillment_link__fulfillment=fulfillment
            ).order_by("-created_at", "-pk")[:30])
            cards.append({
                "fulfillment": fulfillment,
                "actions": available_demo_events(fulfillment.production_status),
                "shipment_code": shipment.tracking_code if shipment else "Chưa có",
                "tracking_state": shipment.validation_status if shipment else "Không có",
                "events": events, "event_count": len(events),
            })
    return render(request, "routing/demo_lifecycle.html", {
        "cards": cards, "error": error,
    })


@staff_member_required
@require_GET
def artwork_routing_review(request, order_id):
    """Read-only metadata comparison for a single Shopify Staging order."""
    order = get_object_or_404(ShopifyOrderStaging, pk=order_id)
    report = build_artwork_routing_review(order)
    return render(request, "routing/artwork_routing_review.html", {
        "report": report,
    })


@staff_member_required
def artwork_file_check(request, order_id, line_id):
    """Staff-only upload/technical preflight; no saved file, no provider request.

    POST is intentionally limited to reading an uploaded local file and rendering
    a transient result. There are NO database writes, approval, or dispatch.
    """
    order = get_object_or_404(ShopifyOrderStaging, pk=order_id)
    line = get_object_or_404(ShopifyLineStaging, pk=line_id, order_id=order.pk)
    result = None
    error = ""
    selected = None
    if request.method == "POST":
        form = ArtworkCheckForm(request.POST, request.FILES)
        if form.is_valid():
            values = form.cleaned_data
            selected = values["provider"]
            try:
                result = inspect_uploaded_artwork(
                    values["artwork"],
                    values["target_width_mm"],
                    values["target_height_mm"],
                    values["min_dpi"],
                )
            except ArtworkInspectionError as exc:
                error = str(exc)
    else:
        form = ArtworkCheckForm()
    decisions = build_all_provider_decisions(line)
    if result is not None and selected is not None:
        updated = build_all_provider_decisions(line, result)
        decisions = [
            updated[i] if entry["provider"] == selected else entry
            for i, entry in enumerate(decisions)
        ]
    return render(request, "routing/artwork_file_check.html", {
        "order": order, "line": line, "form": form,
        "result": result, "error": error, "decisions": decisions,
    })


@staff_member_required
@require_GET
def production_readiness_review(request, order_id):
    """Fail-closed production gate — never approves or calls an API."""
    order = get_object_or_404(ShopifyOrderStaging, pk=order_id)
    return render(request, "routing/production_readiness.html", {
        "report": build_production_readiness(order),
    })


@staff_member_required
def staging_routing_choice(request, order_id, line_id):
    """Staff-only local Product Base assignment and default/override draft."""
    order = get_object_or_404(ShopifyOrderStaging, pk=order_id)
    line = get_object_or_404(ShopifyLineStaging, pk=line_id, order_id=order.pk)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "record_source":
                record_teeinblue_assigned_provider(
                    line_id=line.pk,
                    provider_code=request.POST.get("assigned_provider", ""),
                    source_reference=request.POST.get("source_reference", ""),
                    actor=request.user,
                    confirmed=request.POST.get("confirmed_source") == "on",
                )
                messages.success(
                    request, "Đã ghi nhận nhà in gốc từ Teeinblue Product Base. "
                    "Đây là xác minh thủ công; chưa tạo đơn thật."
                )
            elif action in ("save_draft", "select_provider"):
                selected_provider = request.POST.get("selected_provider", "")
                mode = request.POST.get("routing_mode", "")
                if action == "select_provider":
                    mode = "OVERRIDE" if selected_provider else "ORIGINAL"
                save_staging_routing_draft(
                    line_id=line.pk,
                    mode=mode,
                    selected_provider=selected_provider,
                    reason=request.POST.get("reason", ""),
                    actor=request.user,
                    confirmed=request.POST.get("confirmed_draft") == "on",
                )
                messages.success(
                    request, "Đã lưu lựa chọn điều phối NHÁP (không gửi API)."
                )
            elif action == "send_dreamship":
                intent = get_object_or_404(PilotDispatchIntent, line=line, provider="DREAMSHIP")
                dispatch = send_dreamship(
                    intent_id=intent.pk, actor=request.user,
                    reference=request.POST.get("dreamship_reference", "").strip(),
                    confirmed=request.POST.get("confirm_dreamship") == "on",
                )
                if dispatch.state == "ACCEPTED":
                    messages.success(request, "Dreamship đã nhận đơn và Warmistry đã liên kết tracking.")
                else:
                    messages.error(request, "Cần đối soát mã đơn Dreamship trước khi tiếp tục.")
            else:
                raise StagingRoutingError("Thao tác điều phối không được hỗ trợ.")
        except (StagingRoutingError, ProviderProbeError, AutoArtworkError) as exc:
            messages.error(request, str(exc))
        return redirect("routing:staging_routing_choice", order_id=order.pk, line_id=line.pk)
    evaluation = evaluate_staging_routing_line(line)
    printify_intent = None
    printify_record = None
    if request.user.is_superuser and evaluation.selected_provider == "PRINTIFY":
        printify_intent = PilotDispatchIntent.objects.filter(line=line, provider="PRINTIFY").first()
        printify_record = PrintifyPilotSubmission.objects.filter(intent=printify_intent).first()
    dreamship_intent = None
    dreamship_dispatch = None
    if request.user.is_superuser and evaluation.selected_provider == "DREAMSHIP":
        dreamship_intent = PilotDispatchIntent.objects.filter(
            line=line, provider="DREAMSHIP", status=PilotDispatchIntent.REVIEWED,
        ).first()
        if dreamship_intent:
            dreamship_dispatch = DreamshipDispatch.objects.filter(intent=dreamship_intent).first()
    return render(request, "routing/staging_routing_choice.html", {
        "printify_intent": printify_intent,
        "dreamship_intent": dreamship_intent,
        "dreamship_dispatch": dreamship_dispatch,
        "dreamship_live": dreamship_live_enabled(),
        "record": printify_record,
        "live": live_enabled(),
        "order": order, "line": line, "evaluation": evaluation,
        "providers": ProviderManualVerification.PROVIDER_CHOICES,
        "events": list(line.staging_routing_events.select_related("actor").all()[:30]),
    })



@staff_member_required
def pilot_review(request, order_id, line_id):
    """Explicit 2-line pilot approval and idempotency workflow; offline only."""
    order = get_object_or_404(ShopifyOrderStaging, pk=order_id)
    line = get_object_or_404(ShopifyLineStaging, pk=line_id, order_id=order.pk)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "request":
                request_pilot_review(
                    line_id=line.pk, actor=request.user,
                    rationale=request.POST.get("rationale", ""),
                    confirmed=request.POST.get("confirmed_request") == "on",
                )
                messages.success(request, "Đã yêu cầu pilot để rà soát nội bộ; chưa gửi đơn.")
            elif action == "review":
                intent = get_object_or_404(PilotDispatchIntent, line=line)
                review_pilot_offline(
                    intent_id=intent.pk, actor=request.user,
                    confirmed=request.POST.get("confirmed_review") == "on",
                )
                messages.success(request, "Owner đã rà soát OFFLINE. Chưa duyệt sản xuất.")
            elif action == "reserve":
                intent = get_object_or_404(PilotDispatchIntent, line=line)
                _, created = reserve_pilot_offline(
                    intent_id=intent.pk, actor=request.user,
                    confirmed=request.POST.get("confirmed_reserve") == "on",
                )
                messages.success(request, (
                    "Đã tạo mã chống trùng OFFLINE, không gửi API."
                    if created else "Đã có mã chống trùng; không tạo thêm."
                ))
            elif action == "revoke":
                intent = get_object_or_404(PilotDispatchIntent, line=line)
                revoke_pilot(intent_id=intent.pk, actor=request.user)
                messages.success(request, "Đã thu hồi; không tái sử dụng slot pilot.")
            else:
                raise PilotGateError("Tác vụ pilot không hợp lệ.")
        except PilotGateError as exc:
            messages.error(request, str(exc))
        return redirect("routing:pilot_review", order_id=order.pk, line_id=line.pk)
    status = pilot_status(line)
    if status["has_reservation"]:
        status["reservation"] = PilotDispatchReservation.objects.get(line=line)
    return render(request, "routing/pilot_review.html", {
        "order": order, "line": line, "status": status,
        "events": list(status["intent"].events.all()[:30]) if status["intent"] else [],
    })



@staff_member_required
@require_GET
def pilot_control_center(request):
    """Combined two-slot pilot work queue, offline and staff-only."""
    intents = list(PilotDispatchIntent.objects.select_related(
        "line__order", "requested_by", "reviewed_by"
    ).order_by("slot_number"))
    records = [
        {"intent": intent, **{
            "fresh": pilot_status(intent.line)["fresh"],
            "has_reservation": PilotDispatchReservation.objects.filter(intent=intent).exists(),
        }}
        for intent in intents
    ]
    return render(request, "routing/pilot_center.html", {
        "pilots": records, "allocated": len(records),
        "requested": sum(x["intent"].status == PilotDispatchIntent.REQUESTED for x in records),
        "reviewed": sum(x["intent"].status == PilotDispatchIntent.REVIEWED for x in records),
        "reserved": sum(x["has_reservation"] for x in records),
    })



@staff_member_required
def api_connections(request):
    """Staff opted-in single read-only API GET; no stored results or writes."""
    checked = ""
    result = None
    error = ""
    if request.method == "POST":
        checked = (request.POST.get("provider") or "").strip().upper()
        try:
            result = run_readonly_probe(
                checked, order_ref=request.POST.get("order_ref", "")
            )
        except ProviderProbeError as exc:
            error = str(exc)
    return render(request, "routing/api_connections.html", {
        "connections": connection_status(),
        "checked": checked, "result": result, "error": error,
    })



@staff_member_required
def teeinblue_reconcile_order(request, order_id):
    """On-demand Seller GET + strict ID link, never a supplier order write."""
    order = get_object_or_404(ShopifyOrderStaging, pk=order_id)
    result, error, matches = None, "", []
    did_search = False
    submitted_id = ""
    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        try:
            if action == "search":
                did_search = True
                records = search_orders_by_display_name(order.order_name)
                # Never show orders with the same display name from other shops.
                gid = order.shopify_order_gid
                shopify_id = gid.rsplit("/", 1)[-1] if gid.startswith("gid://shopify/Order/") else ""
                matches = [r for r in records if r["platform_order_id"] == shopify_id]
            elif action in ("preview", "save"):
                submitted_id = (request.POST.get("teeinblue_id") or "").strip()
                if action == "save" and request.POST.get("explicit_save") != "yes":
                    raise TeeinblueReconcileError(
                        "Phải xác nhận lưu bằng chứng trước khi ghi database."
                    )
                result = preview_teeinblue_order(
                    order=order, teeinblue_id=submitted_id,
                    persist=action == "save", actor=request.user,
                    shop_name=os.getenv("SHOPIFY_SHOP", "").strip(),
                )
            else:
                raise TeeinblueReconcileError("Thao tác không được hỗ trợ.")
        except (TeeinblueReadError, TeeinblueReconcileError) as exc:
            error = str(exc)
    stored = TeeinblueOrderReconciliation.objects.filter(order=order).select_related(
        "checked_by"
    ).first()
    return render(request, "routing/teeinblue_reconcile.html", {
        "order": order, "result": result, "error": error,
        "matches": matches, "did_search": did_search,
        "submitted_id": submitted_id, "stored": stored,
    })



@staff_member_required
def teeinblue_artwork_sync(request, order_id):
    """One staff-initiated Seller GET; optional safe local snapshot."""
    order = get_object_or_404(ShopifyOrderStaging, pk=order_id)
    result, error = None, ""
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action not in ("preview", "save"):
                raise TeeinblueReconcileError("Thao tác không hợp lệ.")
            if action == "save" and request.POST.get("confirm_save") != "yes":
                raise TeeinblueReconcileError("Cần xác nhận lưu metadata đối chiếu.")
            result = sync_artwork(
                order=order, actor=request.user, persist=action == "save",
                shop_name=os.getenv("SHOPIFY_SHOP", "").strip(),
            )
        except (TeeinblueReadError, TeeinblueReconcileError) as exc:
            error = str(exc)
    stored = stored_artwork_report(order)
    return render(request, "routing/teeinblue_artwork_sync.html", {
        "order": order, "result": result, "error": error, "stored": stored,
        "rows": result["rows"] if result else stored["rows"] if stored else [],
    })



@staff_member_required
def automatic_artwork_preflight(request, order_id, line_id):
    """Explicit, transient catalog/artwork read; never mutates a route."""
    order = get_object_or_404(ShopifyOrderStaging, pk=order_id)
    line = get_object_or_404(ShopifyLineStaging, pk=line_id, order_id=order.pk)
    context = line_context(line)
    result, error = None, ""
    provider = context["selected_provider"]
    if request.method == "POST":
        provider = request.POST.get("provider", "")
        action = request.POST.get("action", "")
        try:
            if action not in ("catalog", "file", "both"):
                raise AutoArtworkError("Thao tác không hợp lệ.")
            result = run_preflight(
                line, provider, check_file=action in ("file", "both"),
                check_catalog=action in ("catalog", "both"),
            )
        except AutoArtworkError as exc:
            error = str(exc)
    return render(request, "routing/automatic_artwork.html", {
        "order": order, "line": line, "context": context, "provider": provider,
        "result": result, "error": error,
    })


@staff_member_required
def printify_pilot(request, order_id, line_id):
    """Owner-only separately approved single-unit pilot. No network on GET."""
    order = get_object_or_404(ShopifyOrderStaging, pk=order_id)
    line = get_object_or_404(ShopifyLineStaging, pk=line_id, order=order)
    intent = get_object_or_404(PilotDispatchIntent, line=line, provider="PRINTIFY")
    if not request.user.is_superuser:
        return HttpResponseForbidden("Chỉ owner được truy cập hồ sơ Printify pilot.")
    record = PrintifyPilotSubmission.objects.filter(intent=intent).first()
    if request.method == "POST":
        action = request.POST.get("action")
        def checked(*names):
            return all(request.POST.get(name) == "on" for name in names)
        try:
            if action == "prepare":
                if not checked("confirm_quote"):
                    raise ProviderProbeError("Cần xác nhận gửi dữ liệu giao hàng đến Printify để tính phí.")
                prepare_pilot(intent_id=intent.pk, actor=request.user)
                messages.success(request, "Đã chuẩn bị hồ sơ và phí vận chuyển; chưa tạo đơn.")
            elif record is None:
                raise ProviderProbeError("Cần chuẩn bị hồ sơ trước.")
            elif action == "approve":
                raw = request.POST.get("max_cost_minor", "")
                if not raw.isascii() or not raw.isdigit() or len(raw) > 6:
                    raise ProviderProbeError("Nhập trần chi phí bằng số nguyên USD cents.")
                approve_pilot(intent_id=intent.pk, actor=request.user,
                    max_cost_minor=int(raw),
                    confirmed=checked("confirm_manual", "confirm_source", "confirm_artwork",
                                      "confirm_cost", "confirm_recipient"))
                messages.success(request, "Đã duyệt trần chi phí và hồ sơ; chưa Create.")
            elif action == "create":
                result = create_pilot_order(intent_id=intent.pk, actor=request.user,
                    typed_reference=request.POST.get("typed_reference", "").strip(),
                    confirmed=checked("confirm_create", "confirm_manual", "confirm_source"))
                messages.success(request, "Kết quả Create: " + result.state + ". Cần GET đối soát, không retry.")
            elif action == "reconcile":
                result = reconcile_pilot(intent_id=intent.pk, actor=request.user,
                    provider_order_id=request.POST.get("provider_order_id", ""))
                messages.success(request, "Đã đọc trạng thái Printify: " + result.provider_status)
            elif action == "send":
                result = send_pilot_to_production(intent_id=intent.pk, actor=request.user,
                    typed_reference=request.POST.get("typed_reference", "").strip(),
                    confirmed=checked("confirm_send", "confirm_manual", "confirm_source",
                                      "confirm_artwork", "confirm_cost"))
                messages.success(request, "Kết quả Send: " + result.state + ". Cần GET xác nhận sản xuất.")
            else:
                raise ProviderProbeError("Tác vụ Printify không hợp lệ.")
        except ProviderProbeError as exc:
            messages.error(request, str(exc))
        except PrintifyPilotSubmission.DoesNotExist:
            messages.error(request, "Hồ sơ không còn tồn tại; tải lại.")
        return redirect("routing:printify_pilot", order_id=order.pk, line_id=line.pk)
    return render(request, "routing/printify_pilot.html", {
        "order": order, "line": line, "intent": intent, "record": record,
        "live": live_enabled(),
        "readback": bool(record and record.state in record.READBACK_STATES),
        "events": intent.events.all()[:30],
    })


@staff_member_required
@require_POST
def dashboard_live_sync(request):
    # The worker usually refreshes staging before the dashboard polls it.
    if ShopifyOrderStaging.objects.filter(
        last_synced_at__gte=timezone.now() - timedelta(seconds=60),
    ).exists():
        return JsonResponse({"status": "recent"})
    # Tabs share a throttle on this Django instance.
    if not cache.add("routing:live-sync-shopify", True, timeout=60):
        return JsonResponse({"status": "recent"})
    try:
        sync_latest(limit=100)
    except ShopifyFulfillmentReadError as exc:
        return JsonResponse({"status": "error", "message": str(exc)}, status=502)
    return JsonResponse({"status": "synced"})


@staff_member_required
@require_POST
def dashboard_refresh(request):
    action = request.POST.get("action")
    try:
        if action == "sync":
            messages.success(request, sync_latest())
        elif action == "scopes":
            scopes = check_granted_fulfillment_scopes()
            for name, granted in scopes.items():
                (messages.success if granted else messages.warning)(
                    request, name + (": đã cấp" if granted else ": chưa cấp"))
            messages.info(request, "Quyền được cấp không chứng minh đọc đủ mọi Fulfillment Orders hoặc dữ liệu khách.")
        elif action == "pending":
            results = refresh_pending()
            if not results:
                messages.info(request, "Không có đơn PAID/UNFULFILLED thiếu hoặc cũ snapshot trong phạm vi.")
            for row in results:
                if "error" in row:
                    messages.error(request, row["name"] + ": " + row["error"])
                else:
                    messages.success(request, f'{row["name"]}: {row["status"]} · FO {row["fo"]}')
        elif action == "single":
            raw = request.POST.get("order_id", "")
            if not raw.isascii() or not raw.isdigit() or len(raw) > 12:
                raise ShopifyFulfillmentReadError("Mã đơn nội bộ không hợp lệ.")
            order = get_object_or_404(ShopifyOrderStaging, pk=int(raw))
            info = read_and_save_snapshot(order)
            messages.success(request, f'{order.order_name}: {info["fulfillment_status"]} · FO {info["fulfillment_order_access"]}')
        else:
            raise ShopifyFulfillmentReadError("Thao tác không hợp lệ.")
    except ShopifyFulfillmentReadError as exc:
        messages.error(request, str(exc))
    return redirect("routing:dashboard")
