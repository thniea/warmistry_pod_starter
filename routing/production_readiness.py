"""Fail-closed production readiness from locally synced metadata only.

Teeinblue's manual send policy is reported by the operator, NOT proof an
individual order was never sent. No writes, network, PII or secret exposure.
"""
import os

from .audit import LABELS, classify_staging_order
from .mapping_matrix import PROVIDER_CODES
from .mapping_quality import assess_mapping
from .models import (
    ProviderManualVerification, ProviderProductMapping,
    TeeinblueProviderAssignment, StagingRoutingPlan, TeeinblueOrderReconciliation,
    PrintifyOrderObservation,
)

CREDENTIALS = {
    "Shopify": ("SHOPIFY_SHOP", "SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET"),
    "Teeinblue": ("TEEINBLUE_API_KEY", "TEEINBLUE_ORDER_GET_URL_TEMPLATE"),
    "Printify": ("PRINTIFY_API_TOKEN",),
    "Dreamship": ("DREAMSHIP_API_KEY",),
    "Printway": ("PRINTWAY_ACCESS_TOKEN",),
}

def connector_inventory():
    """Variables present != correct scopes/authentication. Never reveal values."""
    return [{
        "provider": name,
        "variables": ", ".join(keys),
        "configured_locally": all(bool(os.getenv(key, "").strip()) for key in keys),
        "authenticated": False,
        "provider_write_enabled": False,
    } for name, keys in CREDENTIALS.items()]

def build_production_readiness(order):
    """All production dispatch gates remain blocked by design."""
    snapshot = getattr(order, "fulfillment_snapshot", None)
    state = classify_staging_order(order, snapshot)
    teeinblue = TeeinblueOrderReconciliation.objects.filter(order=order).first()
    lines = list(order.lines.all().order_by("pk"))
    mappings = {}
    sku_set = {x.fulfilled_sku.strip() for x in lines if x.fulfilled_sku.strip()}
    variants = {x.variant_title.strip() for x in lines if x.variant_title.strip()}
    if sku_set and variants:
        for m in ProviderProductMapping.objects.filter(
            source_sku__in=sku_set, source_variant__in=variants,
            provider__code__in=PROVIDER_CODES
        ).select_related("provider"):
            mappings[(m.source_sku, m.source_variant, m.provider.code)] = m
    evidence = {}
    if lines:
        for note in ProviderManualVerification.objects.filter(
            line_id__in=[line.pk for line in lines]
        ).order_by("line_id", "-verified_at", "-pk"):
            evidence.setdefault(note.line_id, note)
    rows = []
    for line in lines:
        sku, variant = line.fulfilled_sku.strip(), line.variant_title.strip()
        note = evidence.get(line.pk)
        assigned = TeeinblueProviderAssignment.objects.filter(line=line).first()
        plan = StagingRoutingPlan.objects.filter(line=line).first()
        valid_plan = bool(
            assigned and plan and plan.status == StagingRoutingPlan.DRAFT
            and plan.assignment_version == assigned.version
            and plan.original_provider == assigned.assigned_provider
        )
        rows.append({
            "id": line.pk, "sku": sku, "variant": variant,
            "original_provider": (
                assigned.assigned_provider if assigned else
                note.original_provider if note else ""
            ),
            "teeinblue_assigned_provider": assigned.assigned_provider if assigned else "",
            "teeinblue_assignment_method": assigned.source_method if assigned else "",
            "routing_mode": (
                plan.routing_mode if valid_plan else
                StagingRoutingPlan.ORIGINAL if assigned else "UNASSIGNED"
            ),
            "selected_provider": (
                plan.selected_provider if valid_plan else
                assigned.assigned_provider if assigned else ""
            ),
            "source_state_recorded": note.source_state if note else "UNKNOWN",
            "source_cancellation_api_verified": False,
            "artwork_print_ready": False,
            "mappings": [{
                "provider": code,
                "quality": assess_mapping(mappings.get((sku, variant, code)), code)["status"],
            } for code in PROVIDER_CODES],
        })
    blockers = [
        ("DISPATCH_OWNER", "Chưa chọn hệ thống duy nhất có quyền gửi sản xuất. Teeinblue vẫn có nút Confirm & Send."),
        ("ORIGINAL_PROVIDER", "Chưa có xác nhận độc lập rằng đơn chưa gửi hoặc đã dừng/hủy ở xưởng gốc."),
        ("PROVIDER_API", "Có quyền API không đồng nghĩa mã sản phẩm, hợp đồng tạo/hủy đơn và scopes đã kiểm chứng."),
        ("ARTWORK", "Chưa có file in print-ready và thông số kỹ thuật được nhà in phê duyệt."),
        ("IDEMPOTENCY", "Chưa có production dispatch ledger, reconciliation khi timeout và chống gửi trùng xuyên hệ thống."),
        ("APPROVAL", "Chưa có owner approval độc lập, audit và webhook production."),
    ]
    if PrintifyOrderObservation.objects.filter(order=order).exists():
        blockers.insert(0, ("PROVIDER_ORDER_EXISTS",
                            "Đã có đơn Printify liên kết; phải đối soát từng dòng trước khi gửi lại."))
    if teeinblue and teeinblue.fulfillment_status.strip().lower() in (
        "fulfilled", "partially_fulfilled", "shipped"
    ):
        blockers.insert(0, (
            "TEEINBLUE_FULFILLED",
            "Teeinblue đã có dấu hiệu Fulfilled/Shipped; không được gửi lại xưởng."
        ))
    if any(not row["teeinblue_assigned_provider"] for row in rows):
        blockers.insert(0, (
            "TEEINBLUE_ASSIGNMENT",
            "Có dòng chưa ghi nhận nhà in Product Base Teeinblue; không suy đoán từ SKU."
        ))
    if state in ("FULFILLED", "FULFILLED_STAGING"):
        blockers.insert(0, ("ALREADY_FULFILLED", "Có dấu hiệu Fulfilled/tracking: tuyệt đối không gửi lại."))
    elif state != "STAFF_REVIEW":
        blockers.insert(0, ("SHOPIFY_EVIDENCE", "Dữ liệu Shopify/snapshot/FO chưa đủ tin cậy để duyệt."))
    return {
        "order_id": order.pk, "order_name": order.order_name,
        "state": state, "state_label": LABELS[state],
        "lines": rows, "line_count": len(rows),
        "teeinblue_reconciled": bool(teeinblue),
        "teeinblue_seller_fulfillment": (
            teeinblue.fulfillment_status if teeinblue else "NOT_CHECKED"
        ),
        "connector_inventory": connector_inventory(),
        "teeinblue_manual_send_reported": True,
        "manual_send_proves_not_sent": False,
        "blockers": [{"code": code, "detail": detail} for code,detail in blockers],
        "dispatch_authorized": False, "can_approve": False,
        "create_order_enabled": False, "cancel_order_enabled": False,
        "status": "BLOCKED_PRODUCTION_FOUNDATION",
    }
