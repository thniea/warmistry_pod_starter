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
    customization_image_url = models.URLField('Hình tùy biến', max_length=2000, blank=True)
    design_url = models.URLField('Đường dẫn thiết kế', max_length=2000, blank=True)
    last_synced_at = models.DateTimeField('Đồng bộ gần nhất', auto_now=True)

    def __str__(self):
        return f'{self.order.order_name} — {self.product_title}'

    class Meta:
        verbose_name = 'Dòng Shopify (bản sao kiểm thử)'
        verbose_name_plural = 'Dòng Shopify (bản sao kiểm thử)'
