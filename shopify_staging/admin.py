from django.contrib import admin
from .models import ShopifyOrderStaging, ShopifyLineStaging, ShopifyFulfillmentSnapshot


class ReadOnlyImportAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]


@admin.register(ShopifyOrderStaging)
class ShopifyOrderStagingAdmin(ReadOnlyImportAdmin):
    list_display = ('order_name', 'financial_status', 'fulfillment_status', 'last_synced_at')
    search_fields = ('order_name', 'shopify_order_gid')
    list_filter = ('financial_status', 'fulfillment_status')


@admin.register(ShopifyLineStaging)
class ShopifyLineStagingAdmin(ReadOnlyImportAdmin):
    list_display = ('order', 'product_title', 'quantity', 'has_design', 'last_synced_at')
    search_fields = ('order__order_name', 'product_title', 'customization_id', 'shopify_line_gid')

    @admin.display(boolean=True, description='Có link thiết kế')
    def has_design(self, obj):
        return bool(obj.design_url)


@admin.register(ShopifyFulfillmentSnapshot)
class ShopifyFulfillmentSnapshotAdmin(ReadOnlyImportAdmin):
    list_display = (
        "order", "financial_status", "fulfillment_status",
        "fulfillment_count", "tracking_count", "fulfillment_order_access", "checked_at"
    )
    list_filter = ("fulfillment_status", "fulfillment_order_access")
    search_fields = ("order__order_name",)
