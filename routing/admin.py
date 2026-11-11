from django.contrib import admin

from .models import (
    ProviderDispatchAttempt, ProviderProductMapping,
    ProviderRoute, ProviderRouteEvent, ProviderManualVerification,
    TeeinblueProviderAssignment, StagingRoutingPlan, StagingRoutingEvent,
    PilotDispatchIntent, PilotDispatchReservation, PilotDispatchEvent,
    TeeinblueOrderReconciliation, TeeinblueReconciliationEvent,
)


@admin.register(ProviderProductMapping)
class ProviderProductMappingAdmin(admin.ModelAdmin):
    list_display = (
        "source_sku", "source_variant", "provider", "catalog_item_id",
        "variant_id", "print_provider_id", "print_area_key", "is_default", "is_verified", "is_active"
    )
    list_filter = ("provider", "is_default", "is_verified", "is_active")
    search_fields = ("source_sku", "source_variant", "catalog_item_id", "variant_id", "print_provider_id")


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


@admin.register(ProviderManualVerification)
class ProviderManualVerificationAdmin(admin.ModelAdmin):
    list_display = (
        "line", "original_provider", "requested_provider",
        "source_state", "verified_by", "verified_at",
    )
    readonly_fields = [field.name for field in ProviderManualVerification._meta.fields]
    list_filter = ("original_provider", "requested_provider", "source_state")
    search_fields = ("line__order__order_name", "line__product_title")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return request.user.is_staff

    def has_delete_permission(self, request, obj=None):
        return False



@admin.register(TeeinblueProviderAssignment)
class TeeinblueProviderAssignmentAdmin(admin.ModelAdmin):
    list_display = (
        "line", "assigned_provider", "source_method",
        "version", "recorded_by", "observed_at",
    )
    list_filter = ("assigned_provider", "source_method")
    search_fields = ("line__order__order_name", "line__fulfilled_sku", "source_reference")
    readonly_fields = [field.name for field in TeeinblueProviderAssignment._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StagingRoutingPlan)
class StagingRoutingPlanAdmin(admin.ModelAdmin):
    list_display = (
        "line", "original_provider", "selected_provider",
        "routing_mode", "status", "selected_by", "updated_at",
    )
    list_filter = ("routing_mode", "status", "selected_provider")
    search_fields = ("line__order__order_name", "line__fulfilled_sku")
    readonly_fields = [field.name for field in StagingRoutingPlan._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StagingRoutingEvent)
class StagingRoutingEventAdmin(admin.ModelAdmin):
    list_display = ("line", "event_type", "original_provider", "selected_provider", "created_at")
    list_filter = ("event_type",)
    search_fields = ("line__order__order_name", "line__fulfilled_sku")
    readonly_fields = [field.name for field in StagingRoutingEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False



@admin.register(PilotDispatchIntent)
class PilotDispatchIntentAdmin(admin.ModelAdmin):
    list_display = ("reference", "line", "mode", "provider", "status", "created_at")
    list_filter = ("status", "provider", "mode")
    search_fields = ("reference", "line__order__order_name")
    readonly_fields = [field.name for field in PilotDispatchIntent._meta.fields]
    def has_add_permission(self, request):
        return False
    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PilotDispatchReservation)
class PilotDispatchReservationAdmin(admin.ModelAdmin):
    list_display = ("idempotency_key", "line", "status", "created_at")
    readonly_fields = [field.name for field in PilotDispatchReservation._meta.fields]
    def has_add_permission(self, request):
        return False
    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PilotDispatchEvent)
class PilotDispatchEventAdmin(admin.ModelAdmin):
    list_display = ("event_type", "intent", "actor", "created_at")
    readonly_fields = [field.name for field in PilotDispatchEvent._meta.fields]
    def has_add_permission(self, request):
        return False
    def has_delete_permission(self, request, obj=None):
        return False



@admin.register(TeeinblueOrderReconciliation)
class TeeinblueOrderReconciliationAdmin(admin.ModelAdmin):
    list_display = ("order", "teeinblue_order_id", "platform_order_id", "fulfillment_status", "checked_at")
    list_filter = ("fulfillment_status",)
    search_fields = ("order__order_name", "teeinblue_order_id", "platform_order_id")
    readonly_fields = [field.name for field in TeeinblueOrderReconciliation._meta.fields]
    def has_add_permission(self, request):
        return False
    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(TeeinblueReconciliationEvent)
class TeeinblueReconciliationEventAdmin(admin.ModelAdmin):
    list_display = ("evidence", "event_type", "created_at")
    readonly_fields = [field.name for field in TeeinblueReconciliationEvent._meta.fields]
    def has_add_permission(self, request):
        return False
    def has_delete_permission(self, request, obj=None):
        return False
