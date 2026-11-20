"""Read-only bulk Shopify-to-staging import for recent orders.

Run:
  python manage.py sync_shopify_recent --limit 20
  python manage.py sync_shopify_recent --limit 20 --save

Never reads customer contact data, never creates operational POD orders,
never changes Shopify and never sends fulfillment or notifications.
"""
import os

import requests
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shopify_staging.models import ShopifyLineStaging, ShopifyOrderStaging


QUERY = """
query LatestOrders($first: Int!, $after: String) {
  orders(first: $first, after: $after, sortKey: CREATED_AT, reverse: true) {
    nodes {
      id name displayFinancialStatus displayFulfillmentStatus
      lineItems(first: 100) {
        pageInfo { hasNextPage }
        nodes { id title quantity variantTitle sku customAttributes { key value } }
      }
    }
    pageInfo { endCursor hasNextPage }
  }
}
"""


class Command(BaseCommand):
    help = "Đồng bộ nhiều đơn Shopify gần đây về staging, mặc định chỉ xem trước."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=20, help="1–500 đơn Shopify gần đây")
        parser.add_argument("--save", action="store_true", help="Lưu SQLite staging, không lưu PII")
        parser.add_argument("--preserve-history", action="store_true", help="Bỏ qua đơn có dòng bị xóa, giữ lịch sử")

    def handle(self, *args, **opts):
        limit = opts["limit"]
        if not 1 <= limit <= 500:
            raise CommandError("--limit phải nằm trong 1–500.")
        shop = os.getenv("SHOPIFY_SHOP", "").strip()
        client_id = os.getenv("SHOPIFY_CLIENT_ID", "").strip()
        client_secret = os.getenv("SHOPIFY_CLIENT_SECRET", "").strip()
        version = os.getenv("SHOPIFY_API_VERSION", "2026-10").strip()
        if not (shop.endswith(".myshopify.com") and client_id and client_secret):
            raise CommandError("Thiếu thông tin Shopify trong .env.")

        try:
            auth = requests.post(
                f"https://{shop}/admin/oauth/access_token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": client_secret,
                }, timeout=20,
            )
            if not auth.ok:
                raise CommandError(f"Shopify token HTTP {auth.status_code}.")
            token = auth.json().get("access_token")
            if not token:
                raise CommandError("Shopify không cấp access token.")
            headers = {
                "X-Shopify-Access-Token": token,
                "Content-Type": "application/json",
            }
            orders = []
            cursor = None
            seen_cursors = set()
            while len(orders) < limit:
                n = min(25, limit - len(orders))
                response = requests.post(
                    f"https://{shop}/admin/api/{version}/graphql.json",
                    headers=headers,
                    json={
                        "query": QUERY,
                        "variables": {"first": n, "after": cursor},
                    },
                    timeout=30,
                )
                if not response.ok:
                    raise CommandError(f"Shopify GraphQL HTTP {response.status_code}.")
                payload = response.json()
                if payload.get("errors"):
                    raise CommandError("Shopify trả lỗi GraphQL. Kiểm tra read_orders.")
                conn = ((payload.get("data") or {}).get("orders") or {})
                new = conn.get("nodes") or []
                if not new:
                    break
                orders.extend(new)
                info = conn.get("pageInfo") or {}
                if not info.get("hasNextPage"):
                    break
                new_cursor = info.get("endCursor")
                if not new_cursor or new_cursor in seen_cursors:
                    raise CommandError("Cursor phân trang không hợp lệ; dừng an toàn.")
                seen_cursors.add(new_cursor)
                cursor = new_cursor
        except (requests.RequestException, ValueError) as exc:
            raise CommandError("Lỗi kết nối Shopify hoặc định dạng JSON.") from exc

        candidates = []
        for order in orders:
            if not order.get("id") or not order.get("name"):
                continue
            lines = order.get("lineItems") or {}
            if (lines.get("pageInfo") or {}).get("hasNextPage"):
                self.stdout.write(self.style.WARNING(
                    "Bỏ qua một đơn có hơn 100 dòng để tránh nhập thiếu dữ liệu."
                ))
                continue
            nodes = lines.get("nodes") or []
            if not nodes or any(not x.get("id") for x in nodes):
                self.stdout.write(self.style.WARNING(
                    "Bỏ qua đơn thiếu mã dòng hàng."
                ))
                continue
            candidates.append((order, nodes))
        self.stdout.write(
            f"Nhận {len(orders)} đơn Shopify, {len(candidates)} đơn đủ dữ liệu Staging."
        )
        self.stdout.write("Không truy vấn tên/email/điện thoại/địa chỉ của khách.")
        if not opts["save"]:
            self.stdout.write(self.style.WARNING(
                "DRY RUN: chưa ghi vào database. Thêm --save để đồng bộ staging."
            ))
            return

        saved_count = 0
        with transaction.atomic():
            # Staging queues sort by sync time; write the newest order last.
            for order, lines in reversed(candidates):
                if opts["preserve_history"]:
                    old = ShopifyOrderStaging.objects.select_for_update().filter(shopify_order_gid=order["id"]).first()
                    if old and old.lines.exclude(shopify_line_gid__in=[x["id"] for x in lines]).exists():
                        self.stdout.write(self.style.WARNING("Bỏ qua đơn có dòng bị xóa; giữ lịch sử để đối soát."))
                        continue
                    if old and old.fulfillment_status in ("FULFILLED", "PARTIALLY_FULFILLED") and order.get("displayFulfillmentStatus") not in ("FULFILLED", "PARTIALLY_FULFILLED"):
                        self.stdout.write(self.style.WARNING("Bỏ qua đơn có trạng thái mâu thuẫn Fulfilled; giữ khóa."))
                        continue
                saved_count += 1
                local_order, _ = ShopifyOrderStaging.objects.update_or_create(
                    shopify_order_gid=order["id"],
                    defaults={
                        "order_name": order["name"],
                        "financial_status": order.get("displayFinancialStatus") or "",
                        "fulfillment_status": order.get("displayFulfillmentStatus") or "",
                    },
                )
                incoming_ids = []
                for line in lines:
                    attrs = {
                        x.get("key"): x.get("value") or ""
                        for x in line.get("customAttributes") or []
                        if x.get("key")
                    }
                    design = next((
                        v for k, v in attrs.items()
                        if k.startswith("_tib_design_link") and v
                    ), "")
                    ShopifyLineStaging.objects.update_or_create(
                        shopify_line_gid=line["id"],
                        defaults={
                            "order": local_order,
                            "product_title": line.get("title") or "",
                            "quantity": line.get("quantity") or 0,
                            "customization_id": attrs.get("_customization_id", ""),
                            "fulfilled_sku": attrs.get("_tib_fulfilled_sku", ""),
                            "variant_title": line.get("variantTitle") or "",
                            "shopify_sku": line.get("sku") or "",
                            "customization_image_url": attrs.get("_customization_image", ""),
                            "design_url": design,
                        },
                    )
                    incoming_ids.append(line["id"])
                # Keep stage accurate if the order was edited in Shopify.
                if not opts["preserve_history"]:
                    ShopifyLineStaging.objects.filter(order=local_order).exclude(
                        shopify_line_gid__in=incoming_ids
                    ).delete()
        self.stdout.write(self.style.SUCCESS(
            f"Đã lưu/cập nhật {saved_count} đơn trong Staging. "
            "Không tạo Fulfillment, không gửi email hoặc sửa Shopify."
        ))
