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
