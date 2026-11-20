"""Provider routing for POD orders.

Mapping is SKU/variant specific; marketing collections are NOT used to select a printer.
The MVP sends only SIMULATED orders; real provider integration must be reviewed separately.
"""
from django.conf import settings
from django.db import models
from django.core.exceptions import ValidationError


class ProviderProductMapping(models.Model):
    source_sku = models.CharField("SKU Teeinblue / SKU gốc", max_length=150)
    source_variant = models.CharField("Biến thể nguồn", max_length=255, blank=True)
    provider = models.ForeignKey("pod.Workshop", on_delete=models.PROTECT, related_name="product_mappings")
    catalog_item_id = models.CharField("Mã item tại nhà in", max_length=120)
    variant_id = models.CharField("Mã biến thể tại nhà in", max_length=120)
    print_provider_id = models.CharField(
        "Printify Print Provider ID (VD 39 = SwiftPOD)",
        max_length=32, blank=True, default="",
        help_text="Chỉ dùng với PRINTIFY. Blueprint ID và Variant ID không xác định nhà in con.",
    )
    print_area_key = models.CharField("Vùng in tại nhà in", max_length=100)
    is_default = models.BooleanField("Nhà in mặc định từ Product Base (đã đối chiếu)", default=False)
    is_verified = models.BooleanField("Đã xác minh tương thích", default=False)
    is_active = models.BooleanField("Đang sử dụng", default=True)
    notes = models.TextField("Ghi chú kỹ thuật, không chứa dữ liệu khách", blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source_sku", "source_variant", "provider"],
                name="routing_unique_sku_variant_provider",
            ),
        ]
        ordering = ["source_sku", "provider__name"]
        verbose_name = "Ánh xạ sản phẩm - nhà in"
        verbose_name_plural = "Ánh xạ sản phẩm - nhà in"

    def clean(self):
        super().clean()
        if self.is_verified and self.provider_id and self.provider.code == "PRINTIFY":
            if not self.print_provider_id.isdecimal() or int(self.print_provider_id) < 1:
                raise ValidationError({
                    "print_provider_id": (
                        "Mapping Printify đã xác minh phải có Print Provider ID "
                        "hợp lệ (VD SwiftPOD = 39), không được bỏ trống."
                    ),
                })
            if not self.catalog_item_id.isdecimal() or not self.variant_id.isdecimal():
                raise ValidationError({
                    "catalog_item_id": (
                        "Printify yêu cầu Blueprint ID và Variant ID dạng số. "
                        "Không dùng SKU Teeinblue thay cho Blueprint ID."
                    ),
                })

    def __str__(self):
        return f"{self.source_sku} / {self.source_variant or '-'} → {self.provider.code}"


class ProviderRoute(models.Model):
    DRAFT = "DRAFT"
    SIMULATED = "SIMULATED"
    SENT = "SENT"
    BLOCKED = "BLOCKED"
    STATUS_CHOICES = [
        (DRAFT, "Chưa gửi"),
        (SIMULATED, "Đã gửi mô phỏng"),
        (SENT, "Đã gửi thật qua API"),
        (BLOCKED, "Bị chặn / chờ xác minh"),
    ]
    item = models.OneToOneField(
        "pod.OrderItem", on_delete=models.PROTECT, related_name="provider_route",
    )
    original_provider = models.ForeignKey(
        "pod.Workshop", on_delete=models.PROTECT, null=True, blank=True,
        related_name="original_routes", verbose_name="Nhà in mặc định của Product Base",
    )
    selected_provider = models.ForeignKey(
        "pod.Workshop", on_delete=models.PROTECT, null=True, blank=True,
        related_name="selected_routes", verbose_name="Nhà in được chọn cho đơn",
    )
    mapping = models.ForeignKey(
        ProviderProductMapping, on_delete=models.PROTECT, null=True, blank=True,
        related_name="routes",
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=DRAFT)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    external_order_id = models.CharField(max_length=120, blank=True)
    reason = models.CharField(max_length=300, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Tuyến nhà in theo dòng hàng"
        verbose_name_plural = "Tuyến nhà in theo dòng hàng"

    def __str__(self):
        return f"{self.item} → {self.selected_provider or 'Chưa chọn'} [{self.status}]"


class ProviderDispatchAttempt(models.Model):
    order = models.ForeignKey(
        "pod.CustomerOrder", on_delete=models.PROTECT, related_name="provider_attempts"
    )
    provider = models.ForeignKey(
        "pod.Workshop", on_delete=models.PROTECT, related_name="dispatch_attempts"
    )
    fulfillment = models.ForeignKey(
        "pod.FulfillmentOrder", on_delete=models.PROTECT, related_name="dispatch_attempts"
    )
    idempotency_key = models.CharField(max_length=120, unique=True)
    mode = models.CharField(max_length=24, default="SIMULATION")
    result = models.CharField(max_length=24, default="SIMULATED")
    external_reference = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Lượt gửi nhà in"
        verbose_name_plural = "Lượt gửi nhà in"


class ProviderRouteEvent(models.Model):
    route = models.ForeignKey(
        ProviderRoute, on_delete=models.CASCADE, related_name="events"
    )
    event_type = models.CharField(max_length=60)
    description = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Nhật ký điều phối"
        verbose_name_plural = "Nhật ký điều phối"


class ProviderManualVerification(models.Model):
    """Append-only staff evidence for one Shopify line; not an API send approval.

    A verification is only a human assertion, NOT independent proof of
    provider acceptance, cancellation, or shipping.
    """
    NOT_SENT = "NOT_SENT"
    CANCELLED = "CANCELLED_CONFIRMED"
    ALREADY_SENT = "ALREADY_SENT"
    PRODUCING = "IN_PRODUCTION"
    UNKNOWN = "UNKNOWN"
    SOURCE_STATE_CHOICES = [
        (NOT_SENT, "Chưa gửi nhà in gốc – đã kiểm tra"),
        (CANCELLED, "Đã xác nhận hủy/dừng tại nhà in gốc"),
        (ALREADY_SENT, "Đã gửi nhà in gốc, chưa xác nhận hủy"),
        (PRODUCING, "Đang sản xuất tại nhà in gốc"),
        (UNKNOWN, "Chưa xác minh được"),
    ]
    PROVIDER_CHOICES = [
        ("PRINTIFY", "Printify"),
        ("DREAMSHIP", "Dreamship"),
        ("PRINTWAY", "Printway"),
    ]
    line = models.ForeignKey(
        "shopify_staging.ShopifyLineStaging",
        on_delete=models.PROTECT,
        related_name="manual_verifications",
    )
    original_provider = models.CharField(max_length=20, choices=PROVIDER_CHOICES)
    requested_provider = models.CharField(max_length=20, choices=PROVIDER_CHOICES)
    source_state = models.CharField(max_length=30, choices=SOURCE_STATE_CHOICES)
    evidence_reference = models.CharField(
        "Ghi chú bằng chứng (không có dữ liệu khách)", max_length=250
    )
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
    )
    snapshot_checked_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-verified_at", "-id"]
        verbose_name = "Xác minh nhân viên về nhà in gốc"
        verbose_name_plural = "Nhật ký xác minh nhà in gốc"

    def __str__(self):
        return f"{self.line.order.order_name} – {self.source_state}"



class TeeinblueProviderAssignment(models.Model):
    """Explicit per-order-line Product Base printer, not inferred from SKU.

    STAFF_PRODUCT_BASE means operator checked Teeinblue; not API-proof.
    TEEINBLUE_API is reserved for a future verified read adapter.
    A newer assignment invalidates any existing staging routing plan.
    """
    STAFF_PRODUCT_BASE = "STAFF_PRODUCT_BASE"
    TEEINBLUE_API = "TEEINBLUE_API"
    SOURCE_CHOICES = [
        (STAFF_PRODUCT_BASE, "Nhân viên đối chiếu Product Base trên Teeinblue"),
        (TEEINBLUE_API, "Đọc trực tiếp API Teeinblue đã xác minh"),
    ]
    PROVIDER_CHOICES = ProviderManualVerification.PROVIDER_CHOICES
    line = models.OneToOneField(
        "shopify_staging.ShopifyLineStaging",
        on_delete=models.PROTECT,
        related_name="teeinblue_assignment",
    )
    assigned_provider = models.CharField(max_length=20, choices=PROVIDER_CHOICES)
    source_method = models.CharField(max_length=32, choices=SOURCE_CHOICES)
    source_reference = models.CharField(
        max_length=120,
        help_text="Product Base ID hoặc mã tham chiếu nội bộ; không ghi thông tin khách.",
    )
    version = models.PositiveIntegerField(default=1)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True,
    )
    observed_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.line_id}: {self.assigned_provider} ({self.source_method})"


class StagingRoutingPlan(models.Model):
    """One *draft*, never-sent routing selection per Shopify staging line."""
    ORIGINAL = "ORIGINAL"
    OVERRIDE = "OVERRIDE"
    MODE_CHOICES = [
        (ORIGINAL, "Giữ nhà in Teeinblue"),
        (OVERRIDE, "Đổi nhà in"),
    ]
    DRAFT = "DRAFT"
    STALE = "STALE"
    STATUS_CHOICES = [
        (DRAFT, "Lựa chọn nháp – chưa gửi"),
        (STALE, "Đã thay đổi thông tin nguồn – cần chọn lại"),
    ]
    line = models.OneToOneField(
        "shopify_staging.ShopifyLineStaging",
        on_delete=models.PROTECT,
        related_name="routing_plan",
    )
    original_provider = models.CharField(max_length=20, choices=TeeinblueProviderAssignment.PROVIDER_CHOICES)
    selected_provider = models.CharField(max_length=20, choices=TeeinblueProviderAssignment.PROVIDER_CHOICES)
    routing_mode = models.CharField(max_length=12, choices=MODE_CHOICES)
    assignment_version = models.PositiveIntegerField()
    mapping = models.ForeignKey(
        ProviderProductMapping, on_delete=models.PROTECT, null=True, blank=True,
        related_name="staging_routing_plans",
    )
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=DRAFT)
    reason = models.CharField(max_length=250, blank=True)
    selected_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.line_id}: {self.original_provider} → {self.selected_provider} ({self.status})"


class StagingRoutingEvent(models.Model):
    """Append-only audit of source assignment and draft routing decisions."""
    line = models.ForeignKey(
        "shopify_staging.ShopifyLineStaging",
        on_delete=models.PROTECT,
        related_name="staging_routing_events",
    )
    event_type = models.CharField(max_length=40)
    original_provider = models.CharField(max_length=20, blank=True)
    selected_provider = models.CharField(max_length=20, blank=True)
    description = models.CharField(max_length=250, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]



class PilotDispatchIntent(models.Model):
    """A *non-sendable* one-off pilot allocation for one Shopify staging line.

    This is explicitly not a manufacturing Order Create transaction.
    Max two lifetime allocations prevent reopening a revoked slot to silently
    send extra real orders. Production transport remains hard-disabled.
    """
    REQUESTED = "REQUESTED"
    REVIEWED = "REVIEWED_OFFLINE"
    REVOKED = "REVOKED"
    STATUS_CHOICES = [
        (REQUESTED, "Nhân viên yêu cầu kiểm tra pilot"),
        (REVIEWED, "Chủ sở hữu đã rà soát nội bộ (chưa được gửi)"),
        (REVOKED, "Thu hồi yêu cầu pilot"),
    ]
    line = models.OneToOneField(
        "shopify_staging.ShopifyLineStaging", on_delete=models.PROTECT,
        related_name="pilot_intent",
    )
    route_fingerprint = models.CharField(max_length=64)
    slot_number = models.PositiveSmallIntegerField(
        unique=True, choices=[(1, "Pilot 1"), (2, "Pilot 2")],
        help_text="Hai slot lifetime; không tái sử dụng sau khi thu hồi.",
    )
    provider = models.CharField(max_length=20, choices=ProviderManualVerification.PROVIDER_CHOICES)
    mode = models.CharField(max_length=12, choices=StagingRoutingPlan.MODE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=REQUESTED)
    reference = models.CharField(max_length=80, unique=True)
    rationale = models.CharField(max_length=200)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="pilot_intents_requested",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="pilot_intents_reviewed",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.reference}: {self.provider} [{self.status}]"


class PilotDispatchReservation(models.Model):
    """Unique offline idempotency slot. Never an external provider Order ID."""
    RESERVED = "RESERVED_NO_NETWORK"
    intent = models.OneToOneField(
        PilotDispatchIntent, on_delete=models.PROTECT,
        related_name="reservation",
    )
    line = models.OneToOneField(
        "shopify_staging.ShopifyLineStaging", on_delete=models.PROTECT,
        related_name="pilot_reservation",
    )
    idempotency_key = models.CharField(max_length=80, unique=True)
    request_fingerprint = models.CharField(max_length=64)
    status = models.CharField(max_length=32, default=RESERVED)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
    )
    created_at = models.DateTimeField(auto_now_add=True)


class PilotDispatchEvent(models.Model):
    """Append-only pilot evidence events with no customer address or print URL."""
    intent = models.ForeignKey(
        PilotDispatchIntent, on_delete=models.PROTECT,
        related_name="events",
    )
    event_type = models.CharField(max_length=40)
    description = models.CharField(max_length=220)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]



class TeeinblueOrderReconciliation(models.Model):
    """Sanitized read-only Seller API evidence linked to a verified Shopify ID.

    NEVER stores raw Teeinblue JSON, customer name, address, design URLs,
    shipping instructions, API tokens, or an inferred Product Base printer.
    This evidence does NOT certify that Teeinblue has not sent a print job.
    """
    order = models.OneToOneField(
        "shopify_staging.ShopifyOrderStaging",
        on_delete=models.PROTECT,
        related_name="teeinblue_reconciliation",
    )
    teeinblue_order_id = models.CharField(max_length=80, unique=True)
    platform_order_id = models.CharField(max_length=120)
    teeinblue_order_name = models.CharField(max_length=80, blank=True)
    shop_domain = models.CharField(max_length=180, blank=True)
    financial_status = models.CharField(max_length=40, blank=True)
    fulfillment_status = models.CharField(max_length=40, blank=True)
    teeinblue_status = models.CharField(max_length=40, blank=True)
    item_count = models.PositiveIntegerField(null=True, blank=True)
    known_order_fields = models.JSONField(default=list, blank=True)
    known_item_fields = models.JSONField(default=list, blank=True)
    design_structure_present = models.BooleanField(default=False)
    provider_assignment_verified = models.BooleanField(default=False)
    evidence_fingerprint = models.CharField(max_length=64)
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    checked_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.order.order_name} / Teeinblue {self.teeinblue_order_id}"


class TeeinblueReconciliationEvent(models.Model):
    """Append-only non-PII change record, no remote event/webhook claim."""
    evidence = models.ForeignKey(
        TeeinblueOrderReconciliation, on_delete=models.PROTECT,
        related_name="events",
    )
    event_type = models.CharField(max_length=30)
    previous_fingerprint = models.CharField(max_length=64, blank=True)
    current_fingerprint = models.CharField(max_length=64)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]



class TeeinblueArtworkSnapshot(models.Model):
    """Latest per-line comparison from Seller GET; no customer content or file URL."""
    order = models.OneToOneField(
        "shopify_staging.ShopifyOrderStaging", on_delete=models.PROTECT,
        related_name="teeinblue_artwork_snapshot",
    )
    teeinblue_order_id = models.CharField(max_length=80)
    source_fingerprint = models.CharField(max_length=64)
    local_fingerprint = models.CharField(max_length=64)
    rows = models.JSONField(default=list)
    unmatched_remote_count = models.PositiveIntegerField(default=0)
    remote_count = models.PositiveIntegerField(default=0)
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    checked_at = models.DateTimeField(auto_now=True)



class PrintifyOrderObservation(models.Model):
    """Verified order-level Printify readback; not a line allocation or cancellation."""
    order = models.ForeignKey(
        "shopify_staging.ShopifyOrderStaging", on_delete=models.PROTECT,
        related_name="printify_observations",
    )
    shop_id = models.CharField(max_length=12)
    provider_order_id = models.CharField(max_length=120)
    matched_reference = models.CharField(max_length=120)
    provider_status = models.CharField(max_length=48)
    item_count = models.PositiveIntegerField(default=0)
    shipment_count = models.PositiveIntegerField(default=0)
    tracking_count = models.PositiveIntegerField(default=0)
    shipments = models.JSONField(default=list, blank=True)
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    checked_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["shop_id", "provider_order_id"],
                                    name="routing_unique_printify_order_observation"),
        ]
        ordering = ["-checked_at", "-pk"]



class PrintifyPilotSubmission(models.Model):
    """Single-unit, separately approved Printify pilot, no raw PII/payload."""
    PREPARED = "PREPARED"
    APPROVED = "APPROVED"
    CREATE_IN_FLIGHT = "CREATE_IN_FLIGHT"
    CREATE_UNKNOWN = "CREATE_UNKNOWN"
    CREATE_REPORTED = "CREATE_REPORTED"
    CREATED = "CREATED_VERIFIED"
    SEND_IN_FLIGHT = "SEND_IN_FLIGHT"
    SEND_UNKNOWN = "SEND_UNKNOWN"
    SEND_REPORTED = "SEND_REPORTED"
    PRODUCTION_CONFIRMED = "PRODUCTION_CONFIRMED"
    READBACK_STATES = (
        CREATE_IN_FLIGHT, CREATE_UNKNOWN, CREATE_REPORTED, CREATED,
        SEND_IN_FLIGHT, SEND_UNKNOWN, SEND_REPORTED, PRODUCTION_CONFIRMED,
    )
    intent = models.OneToOneField(PilotDispatchIntent, on_delete=models.PROTECT,
                                  related_name="printify_submission")
    external_id = models.CharField(max_length=80, unique=True)
    shop_id = models.CharField(max_length=12)
    state = models.CharField(max_length=30, default=PREPARED)
    payload_digest = models.CharField(max_length=64)
    route_fingerprint = models.CharField(max_length=64)
    file_sha256 = models.CharField(max_length=64)
    shipping_minor = models.PositiveIntegerField()
    cost_ceiling_minor = models.PositiveIntegerField(null=True, blank=True)
    actual_total_minor = models.PositiveIntegerField(null=True, blank=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                     null=True, blank=True, related_name="printify_pilot_approvals")
    approved_at = models.DateTimeField(null=True, blank=True)
    provider_order_id = models.CharField(max_length=120, blank=True)
    provider_status = models.CharField(max_length=48, blank=True)
    last_result = models.CharField(max_length=60, blank=True)
    prepared_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["shop_id", "provider_order_id"],
                                    condition=~models.Q(provider_order_id=""),
                                    name="routing_unique_printify_pilot_remote"),
        ]


class TrackingNotification(models.Model):
    observation = models.OneToOneField(PrintifyOrderObservation, on_delete=models.PROTECT)
    state = models.CharField(max_length=20, default="SENDING")
    updated_at = models.DateTimeField(auto_now=True)


class ExternalProviderTracking(models.Model):
    order = models.ForeignKey("shopify_staging.ShopifyOrderStaging", on_delete=models.PROTECT)
    provider = models.CharField(max_length=12, choices=(("DREAMSHIP", "Dreamship"), ("PRINTWAY", "Printway")))
    remote_id = models.CharField(max_length=42)
    shipments = models.JSONField(default=list)
    checked_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "remote_id"], name="routing_unique_tracking_remote"),
        ]


class DreamshipDispatch(models.Model):
    intent = models.OneToOneField(PilotDispatchIntent, on_delete=models.PROTECT)
    state = models.CharField(max_length=20, default="SENDING")
    remote_id = models.CharField(max_length=20, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
