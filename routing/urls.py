from django.urls import path
from . import views

app_name = "routing"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("operations/live-sync/", views.dashboard_live_sync, name="dashboard_live_sync"),
    path("operations/refresh/", views.dashboard_refresh, name="dashboard_refresh"),
    path("operations/export/", views.operations_csv, name="operations_csv"),
    path("pilot/", views.pilot_control_center, name="pilot_center"),
    path("connections/", views.api_connections, name="api_connections"),
    path("order/<int:order_id>/", views.order_route, name="order"),
    path("shopify/<int:order_id>/", views.staging_order_review, name="staging_review"),
    path("shopify/<int:order_id>/teeinblue/", views.teeinblue_reconcile_order, name="teeinblue_reconcile"),
    path("shopify/<int:order_id>/teeinblue-artwork/", views.teeinblue_artwork_sync, name="teeinblue_artwork_sync"),
    path("shopify/<int:order_id>/artwork-review/", views.artwork_routing_review, name="artwork_review"),
    path("shopify/<int:order_id>/production-readiness/", views.production_readiness_review, name="production_readiness"),
    path("shopify/<int:order_id>/line/<int:line_id>/route/", views.staging_routing_choice, name="staging_routing_choice"),
    path("shopify/<int:order_id>/line/<int:line_id>/printify-pilot/", views.printify_pilot, name="printify_pilot"),
    path("shopify/<int:order_id>/line/<int:line_id>/pilot/", views.pilot_review, name="pilot_review"),
    path("shopify/<int:order_id>/line/<int:line_id>/artwork-check/", views.artwork_file_check, name="artwork_file_check"),
    path("shopify/<int:order_id>/line/<int:line_id>/auto-artwork/", views.automatic_artwork_preflight, name="automatic_artwork"),
    path("mapping-matrix/", views.mapping_matrix, name="mapping_matrix"),
    path("audit/", views.batch_audit, name="batch_audit"),
    path("demo-payload/", views.demo_payload, name="demo_payload"),
    path("adapter-preview/", views.adapter_preview, name="adapter_preview"),
    path("demo-lifecycle/", views.demo_lifecycle, name="demo_lifecycle"),
]
