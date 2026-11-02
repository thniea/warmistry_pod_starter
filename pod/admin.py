from django.contrib import admin
from .models import (
    Customer, ProductCategory, Product, Workshop, WorkshopCapability,
    CustomerOrder, OrderItem, OrderItemDesign, AllocationDecision, FulfillmentOrder,
    FulfillmentOrderItem, ShipmentTracking, EmailLog,
)


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    fields = ('product_name', 'variant_label', 'category', 'quantity', 'unit_price')


@admin.register(CustomerOrder)
class CustomerOrderAdmin(admin.ModelAdmin):
    list_display = ('order_number', 'customer_name', 'financial_status', 'order_status', 'total_amount', 'created_at')
    list_filter = ('financial_status', 'order_status')
    search_fields = ('order_number', 'shopify_order_gid', 'customer_name', 'customer_email')
    inlines = [OrderItemInline]


class WorkshopCapabilityInline(admin.TabularInline):
    model = WorkshopCapability
    extra = 0


@admin.register(Workshop)
class WorkshopAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'active')
    list_filter = ('active',)
    search_fields = ('code', 'name')
    inlines = [WorkshopCapabilityInline]


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('sku', 'name', 'category', 'active')
    list_filter = ('category', 'active')


@admin.register(AllocationDecision)
class AllocationDecisionAdmin(admin.ModelAdmin):
    list_display = ('item', 'proposed_workshop', 'approved_workshop', 'status', 'approved_by', 'approved_at')
    list_filter = ('status',)


class FulfillmentOrderItemInline(admin.TabularInline):
    model = FulfillmentOrderItem
    extra = 0


@admin.register(FulfillmentOrder)
class FulfillmentOrderAdmin(admin.ModelAdmin):
    list_display = ('code', 'order', 'workshop', 'production_status', 'sent_at')
    search_fields = ('code', 'order__order_number', 'workshop__name')
    list_filter = ('production_status',)
    inlines = [FulfillmentOrderItemInline]


@admin.register(ShipmentTracking)
class ShipmentTrackingAdmin(admin.ModelAdmin):
    list_display = ('fulfillment', 'tracking_code', 'validation_status', 'updated_at')


@admin.register(EmailLog)
class EmailLogAdmin(admin.ModelAdmin):
    list_display = ('recipient', 'order', 'fulfillment', 'result', 'sent_at')
    list_filter = ('result',)


admin.site.register(OrderItemDesign)
admin.site.register(ProductCategory)
admin.site.register(Customer)
