"""Read-only snapshot of selected Shopify orders. No customer PII, no production fulfillment."""
from django.db import models


class ShopifyOrderStaging(models.Model):
    shopify_order_gid = models.CharField('Mã Shopify Order GID', max_length=120, unique=True)
    order_name = models.CharField('Mã hiển thị đơn', max_length=60)
    financial_status = models.CharField('Trạng thái thanh toán', max_length=40, blank=True)
    fulfillment_status = models.CharField('Trạng thái fulfillment ở Shopify', max_length=40, blank=True)
    last_synced_at = models.DateTimeField('Đồng bộ gần nhất', auto_now=True)

    def __str__(self):
        return self.order_name

    class Meta:
        verbose_name = 'Đơn Shopify (bản sao kiểm thử)'
        verbose_name_plural = 'Đơn Shopify (bản sao kiểm thử)'


class ShopifyLineStaging(models.Model):
    shopify_line_gid = models.CharField('Mã Shopify Line Item GID', max_length=120, unique=True)
    order = models.ForeignKey(ShopifyOrderStaging, on_delete=models.CASCADE, related_name='lines')
    product_title = models.CharField('Tên sản phẩm', max_length=500)
    quantity = models.PositiveIntegerField('Số lượng')
    customization_id = models.CharField('Mã tùy biến Teeinblue', max_length=150, blank=True)
    fulfilled_sku = models.CharField('SKU Teeinblue', max_length=150, blank=True)
    # Preserve Shopify's purchased variant title at order creation. This is
    # essential to distinguish Glass/Ceramic, size and other physical variants.
    variant_title = models.CharField(
        'Biến thể Shopify tại thời điểm đặt', max_length=255, blank=True
    )
    shopify_sku = models.CharField('SKU Shopify', max_length=150, blank=True)
    customization_image_url = models.URLField('Hình tùy biến', max_length=2000, blank=True)
    design_url = models.URLField('Đường dẫn thiết kế', max_length=2000, blank=True)
    last_synced_at = models.DateTimeField('Đồng bộ gần nhất', auto_now=True)

    def __str__(self):
        return f'{self.order.order_name} — {self.product_title}'

    class Meta:
        verbose_name = 'Dòng Shopify (bản sao kiểm thử)'
        verbose_name_plural = 'Dòng Shopify (bản sao kiểm thử)'


class ShopifyFulfillmentSnapshot(models.Model):
    """Shopify status audit, not proof of Teeinblue production state.

    Stores only statuses, counts, and assigned fulfillment location names.
    No customer address, email, name or tracking number is stored.
    """
    order = models.OneToOneField(
        ShopifyOrderStaging, on_delete=models.CASCADE, related_name="fulfillment_snapshot"
    )
    financial_status = models.CharField(max_length=40, blank=True)
    fulfillment_status = models.CharField(max_length=40, blank=True)
    fulfillment_count = models.PositiveIntegerField(default=0)
    tracking_count = models.PositiveIntegerField(default=0)
    fulfillment_statuses = models.JSONField(default=list, blank=True)
    fulfillment_order_access = models.CharField(max_length=40, default="UNAVAILABLE")
    fulfillment_orders = models.JSONField(default=list, blank=True)
    checked_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Ảnh trạng thái Fulfillment Shopify"
        verbose_name_plural = "Trạng thái Fulfillment Shopify đã kiểm tra"

    def __str__(self):
        return f"{self.order.order_name} – {self.fulfillment_status}"
