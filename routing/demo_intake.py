"""Intake for the isolated coursework demo. No storefront or supplier writes."""
import base64
import hashlib
import hmac
import json
import re
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from pod.models import CustomerOrder, OrderItem, OrderItemDesign, Product
from shopify_staging.models import ShopifyLineStaging, ShopifyOrderStaging
from .models import DemoArtwork, DemoIntakeDelivery
from .services import RoutingError

FIXTURE_PREFIX = "fixture:warmistry:"
DEMO_ORDER_PREFIX = "DEMO-ROUTE-UAT-"


def gid(value, kind, fixture):
    prefix = FIXTURE_PREFIX + kind + ":" if fixture else f"gid://shopify/{kind}/"
    if not isinstance(value, str) or not re.fullmatch(re.escape(prefix) + r"[0-9]{1,25}", value):
        raise RoutingError("Mã đơn hoặc dòng hàng không hợp lệ.")
    return value


def field(value, length):
    if not isinstance(value, str) or len(value) > length:
        raise RoutingError("Trường dữ liệu không hợp lệ.")
    return value.strip()


@transaction.atomic
def stage(payload, *, fixture=False):
    if payload.get("test") is not True:
        raise RoutingError("Chỉ tiếp nhận đơn thử nghiệm.")
    order_gid = gid(payload.get("admin_graphql_api_id"), "Order", fixture)
    name = field(payload.get("name", ""), 60)
    payment = field(payload.get("financial_status", ""), 40).upper()
    rows = payload.get("line_items")
    if not name or not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise RoutingError("Đơn thiếu mã hiển thị hoặc dòng hàng.")
    order, _ = ShopifyOrderStaging.objects.get_or_create(
        shopify_order_gid=order_gid, defaults={"order_name": name},
    )
    order = ShopifyOrderStaging.objects.select_for_update().get(pk=order.pk)
    order.order_name = name
    order.financial_status = payment
    order.save(update_fields=["order_name", "financial_status", "last_synced_at"])
    ids = set()
    for row in rows:
        line_gid = gid(row.get("admin_graphql_api_id"), "LineItem", fixture)
        quantity = row.get("quantity")
        if line_gid in ids or type(quantity) is not int or not 1 <= quantity <= 1000:
            raise RoutingError("Dòng hàng lặp hoặc có số lượng không hợp lệ.")
        ids.add(line_gid)
        values = {
            "product_title": field(row.get("title", ""), 200),
            "quantity": quantity,
            "shopify_sku": field(row.get("sku") or "", 150),
            "variant_title": field(row.get("variant_title") or "", 100),
        }
        if fixture:
            attributes = {p["name"]: p["value"] for p in row.get("properties", [])}
            values["customization_id"] = field(attributes.get("demo_customization_id", ""), 150)
            values["design_url"] = field(attributes.get("demo_design_url", ""), 1000)
        line, created = ShopifyLineStaging.objects.get_or_create(
            shopify_line_gid=line_gid, defaults={"order": order, **values},
        )
        if line.order_id != order.pk:
            raise RoutingError("Dòng hàng đã thuộc một đơn khác.")
        if fixture and not created:
            # A replay with a missing URL must preserve an already received design.
            for key in ("design_url", "customization_id"):
                if not values[key]:
                    values.pop(key)
            ShopifyLineStaging.objects.filter(pk=line.pk).update(**values)
    if fixture and order.lines.exclude(shopify_line_gid__in=ids).exists():
        raise RoutingError("Fixture không còn khớp danh sách dòng đã tiếp nhận.")
    return order


def fixture_status(order):
    if order.financial_status != "PAID":
        return "PAYMENT_REQUIRED"
    for row in order.lines.all():
        if not Product.objects.filter(sku=row.shopify_sku, active=True).exists():
            return "SKU_NOT_MAPPED"
        if not row.design_url or not row.customization_id:
            return "WAITING_DESIGN"
    return "READY"


@transaction.atomic
def import_fixture(staging_order):
    staging_order = ShopifyOrderStaging.objects.select_for_update().get(pk=staging_order.pk)
    if not staging_order.shopify_order_gid.startswith(FIXTURE_PREFIX):
        raise RoutingError("Chỉ import fixture mô phỏng trên màn hình này.")
    number = DEMO_ORDER_PREFIX + staging_order.shopify_order_gid.rsplit(":", 1)[-1]
    existing = CustomerOrder.objects.filter(order_number=number).first()
    if existing:
        return existing
    status = fixture_status(staging_order)
    if status != "READY":
        raise RoutingError(status)
    rows = list(staging_order.lines.order_by("pk"))
    price = Decimal("100000")
    order = CustomerOrder.objects.create(
        order_number=number, customer_name="Khách hàng mô phỏng",
        customer_email="demo@example.test", shipping_address="Địa chỉ giả lập",
        total_amount=sum(row.quantity * price for row in rows), currency_code="VND",
        financial_status="SIMULATED_PAID", order_status="DESIGN_REVIEW",
    )
    for row in rows:
        product = Product.objects.get(sku=row.shopify_sku)
        item = OrderItem.objects.create(
            order=order, product=product, product_name=row.product_title,
            category=product.category, variant_label=row.variant_title,
            quantity=row.quantity, unit_price=price,
        )
        OrderItemDesign.objects.create(
            item=item, file_url=row.design_url, asset_url=row.design_url,
        )
        DemoArtwork.objects.create(item=item, source_line=row, customization_id=row.customization_id)
    return order


@csrf_exempt
@require_POST
def shopify_test_webhook(request):
    import os
    secret = os.getenv("WARMISTRY_DEV_WEBHOOK_SECRET", "")
    shop = os.getenv("WARMISTRY_DEV_SHOP", "").strip().lower()
    if not secret or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.myshopify\.com", shop):
        return JsonResponse({"error": "disabled"}, status=503)
    if len(request.body) > 512_000:
        return JsonResponse({"error": "too_large"}, status=413)
    expected = base64.b64encode(hmac.digest(secret.encode(), request.body, hashlib.sha256))
    supplied = request.headers.get("X-Shopify-Hmac-SHA256", "").encode()
    if not hmac.compare_digest(expected, supplied):
        return JsonResponse({"error": "invalid_signature"}, status=401)
    if (request.headers.get("X-Shopify-Shop-Domain", "").lower() != shop
        or request.headers.get("X-Shopify-Topic") != "orders/create"
        or not request.headers.get("X-Shopify-Event-Id", "").strip()):
        return JsonResponse({"error": "unaccepted_delivery"}, status=403)
    try:
        payload = json.loads(request.body)
        if payload.get("test") is not True:
            return JsonResponse({"status": "ignored"})
        event_id = field(request.headers["X-Shopify-Event-Id"], 150)
        with transaction.atomic():
            _, created = DemoIntakeDelivery.objects.get_or_create(event_id=event_id)
            if not created:
                return JsonResponse({"status": "duplicate"})
            staged = stage(payload)
    except (ValueError, AttributeError, KeyError, TypeError, RoutingError, IntegrityError):
        return JsonResponse({"error": "invalid_order"}, status=400)
    return JsonResponse({"status": "staged", "id": staged.pk})
