"""MVP SKELETON only; adjust to the team's approved ERD before final production."""
from decimal import Decimal
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models


class Customer(models.Model):
    shopify_customer_gid = models.CharField(max_length=120, unique=True, null=True, blank=True)
    name = models.CharField(max_length=150)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=25, blank=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = 'Khách hàng'
        verbose_name_plural = 'Khách hàng'


class ProductCategory(models.Model):
    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=100)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = 'Loại sản phẩm'
        verbose_name_plural = 'Loại sản phẩm'


class Product(models.Model):
    sku = models.CharField(max_length=80, unique=True)
    name = models.CharField(max_length=200)
    category = models.ForeignKey(ProductCategory, on_delete=models.PROTECT)
    shopify_product_gid = models.CharField(max_length=120, unique=True, null=True, blank=True)
    active = models.BooleanField(default=True)

    def __str__(self):
        return f'{self.sku} – {self.name}'

    class Meta:
        verbose_name = 'Sản phẩm'
        verbose_name_plural = 'Sản phẩm'


class Workshop(models.Model):
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    active = models.BooleanField(default=True)
    categories = models.ManyToManyField(ProductCategory, through='WorkshopCapability', blank=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = 'Xưởng gia công'
        verbose_name_plural = 'Xưởng gia công'


class WorkshopCapability(models.Model):
    workshop = models.ForeignKey(Workshop, on_delete=models.CASCADE)
    category = models.ForeignKey(ProductCategory, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['workshop', 'category'], name='unique_workshop_category')]
        verbose_name = 'Năng lực xưởng'
        verbose_name_plural = 'Năng lực xưởng'

    def __str__(self):
        return f'{self.workshop} – {self.category}'


class CustomerOrder(models.Model):
    order_number = models.CharField(max_length=40, unique=True)
    shopify_order_gid = models.CharField(max_length=120, unique=True, null=True, blank=True)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, null=True, blank=True)
    customer_name = models.CharField(max_length=150)
    customer_email = models.EmailField()
    shipping_address = models.TextField()
    total_amount = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal('0'))])
    currency_code = models.CharField(
        max_length=3,
        blank=True,
        default=''
    )
    financial_status = models.CharField(max_length=40, default='UNCONFIRMED')
    order_status = models.CharField(max_length=40, default='New')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.order_number

    class Meta:
        verbose_name = 'Đơn hàng gốc'
        verbose_name_plural = 'Đơn hàng gốc'


class OrderItem(models.Model):
    order = models.ForeignKey(CustomerOrder, on_delete=models.CASCADE, related_name='items')
    shopify_line_item_gid = models.CharField(max_length=120, unique=True, null=True, blank=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, null=True, blank=True)
    product_name = models.CharField(max_length=200)
    variant_label = models.CharField(max_length=100, blank=True)
    category = models.ForeignKey(ProductCategory, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0'))])

    def __str__(self):
        return f'{self.order.order_number} – {self.product_name}'

    class Meta:
        verbose_name = 'Dòng sản phẩm trong đơn'
        verbose_name_plural = 'Dòng sản phẩm trong đơn'


class OrderItemDesign(models.Model):
    """A separate design for each ordered line; no actual Teeinblue sync yet."""
    item = models.OneToOneField(OrderItem, on_delete=models.CASCADE, related_name='design')
    asset_url = models.URLField(max_length=1000, blank=True)
    preview_url = models.URLField(max_length=1000, blank=True)
    file_url = models.URLField(max_length=1000, blank=True)
    confirmed = models.BooleanField(default=False)
    file_valid = models.BooleanField(default=False)

    def __str__(self):
        return f'Thiết kế dòng {self.item_id}'

    class Meta:
        verbose_name = 'Thiết kế dòng hàng'
        verbose_name_plural = 'Thiết kế dòng hàng'


class AllocationDecision(models.Model):
    PROPOSED = 'Proposed'
    APPROVED = 'Approved'
    REJECTED = 'Rejected'
    STATUS_CHOICES = [(PROPOSED, 'Đề xuất'), (APPROVED, 'Đã duyệt'), (REJECTED, 'Từ chối')]
    item = models.ForeignKey(OrderItem, on_delete=models.CASCADE, related_name='allocation_decisions')
    proposed_workshop = models.ForeignKey(Workshop, on_delete=models.PROTECT, related_name='proposals')
    approved_workshop = models.ForeignKey(Workshop, on_delete=models.PROTECT, null=True, blank=True, related_name='approvals')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=PROPOSED)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)

    def clean(self):
        if self.status == self.APPROVED and (not self.approved_workshop_id or not self.approved_by_id or not self.approved_at):
            raise ValidationError('Phân bổ đã duyệt phải có xưởng được duyệt, nhân viên và thời điểm phê duyệt.')
        if self.approved_workshop_id and self.item_id and not WorkshopCapability.objects.filter(
            workshop_id=self.approved_workshop_id, category_id=self.item.category_id
        ).exists():
            raise ValidationError('Xưởng được duyệt không có năng lực thực hiện loại sản phẩm này.')

    def __str__(self):
        return f'{self.item_id} – {self.status}'

    class Meta:
        verbose_name = 'Quyết định phân bổ'
        verbose_name_plural = 'Quyết định phân bổ'


class FulfillmentOrder(models.Model):
    code = models.CharField(max_length=40, unique=True)
    order = models.ForeignKey(CustomerOrder, on_delete=models.PROTECT, related_name='fulfillments')
    workshop = models.ForeignKey(Workshop, on_delete=models.PROTECT)
    production_status = models.CharField(max_length=30, default='Queued')
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        # Sprint 3 simplification: one fulfillment per workshop per customer order.
        constraints = [models.UniqueConstraint(fields=['order', 'workshop'], name='unique_order_workshop_fulfillment')]
        verbose_name = 'Đơn Fulfillment'
        verbose_name_plural = 'Đơn Fulfillment'

    def __str__(self):
        return f'{self.code} – {self.workshop}'


class FulfillmentOrderItem(models.Model):
    fulfillment = models.ForeignKey(FulfillmentOrder, on_delete=models.CASCADE, related_name='lines')
    item = models.OneToOneField(OrderItem, on_delete=models.PROTECT, related_name='fulfillment_link')

    def clean(self):
        if not self.fulfillment_id or not self.item_id:
            return
        if self.fulfillment.order_id != self.item.order_id:
            raise ValidationError('Dòng sản phẩm và đơn Fulfillment phải thuộc cùng đơn hàng gốc.')
        valid_approval = AllocationDecision.objects.filter(
            item=self.item, status=AllocationDecision.APPROVED,
            approved_workshop=self.fulfillment.workshop,
            approved_by__isnull=False, approved_at__isnull=False,
        ).exists()
        if not valid_approval:
            raise ValidationError('Dòng hàng chỉ được gộp khi có phân bổ xưởng đã được nhân viên phê duyệt.')

    def __str__(self):
        return f'{self.fulfillment.code} – {self.item_id}'

    class Meta:
        verbose_name = 'Dòng thuộc đơn Fulfillment'
        verbose_name_plural = 'Dòng thuộc đơn Fulfillment'


class ShipmentTracking(models.Model):
    fulfillment = models.OneToOneField(FulfillmentOrder, on_delete=models.CASCADE, related_name='shipment')
    tracking_code = models.CharField(max_length=100)
    validation_status = models.CharField(max_length=30, default='Not_Checked')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.fulfillment.code} – {self.tracking_code}'

    class Meta:
        verbose_name = 'Theo dõi giao hàng'
        verbose_name_plural = 'Theo dõi giao hàng'


class EmailLog(models.Model):
    order = models.ForeignKey(CustomerOrder, on_delete=models.PROTECT)
    fulfillment = models.ForeignKey(FulfillmentOrder, on_delete=models.PROTECT, null=True, blank=True)
    recipient = models.EmailField()
    subject = models.CharField(max_length=250)
    result = models.CharField(max_length=20, default='Queued')
    sent_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True)

    class Meta:
        verbose_name = 'Nhật ký email'
        verbose_name_plural = 'Nhật ký email'

    def __str__(self):
        return f'{self.recipient} – {self.result}'
