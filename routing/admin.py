from django.contrib import admin

from .models import (
    ProviderDispatchAttempt, ProviderProductMapping,
    ProviderRoute, ProviderRouteEvent,
)


@admin.register(ProviderProductMapping)
class ProviderProductMappingAdmin(admin.ModelAdmin):
    list_display = (
        "source_sku", "source_variant", "provider", "catalog_item_id",
        "variant_id", "print_area_key", "is_default", "is_verified", "is_active"
    )
    list_filter = ("provider", "is_default", "is_verified", "is_active")
    search_fields = ("source_sku", "source_variant", "catalog_item_id", "variant_id")


@admin.register(ProviderRoute)
class ProviderRouteAdmin(admin.ModelAdmin):
    list_display = (
        "item", "original_provider", "selected_provider",
        "status", "decided_by", "decided_at"
    )
    list_filter = ("status", "selected_provider")
    search_fields = ("item__order__order_number", "item__product_name")
    readonly_fields = (
        "item", "original_provider", "selected_provider", "mapping", "status",
        "decided_by", "decided_at", "sent_at", "external_order_id",
        "reason", "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ProviderDispatchAttempt)
class ProviderDispatchAttemptAdmin(admin.ModelAdmin):
    list_display = ("order", "provider", "fulfillment", "mode", "result", "created_at")
    readonly_fields = [
        f.name for f in ProviderDispatchAttempt._meta.fields
    ]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ProviderRouteEvent)
class ProviderRouteEventAdmin(admin.ModelAdmin):
    list_display = ("route", "event_type", "created_at")
    readonly_fields = [f.name for f in ProviderRouteEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
