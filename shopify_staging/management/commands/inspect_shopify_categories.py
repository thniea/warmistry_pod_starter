"""Inspect Shopify product classifications for one staged order (read-only).

Requires read_orders + read_products. Never accesses customer information.
Usage: python manage.py inspect_shopify_categories --order WIT1001
"""
import os
import re

import requests
from django.core.management.base import BaseCommand, CommandError

from shopify_staging.models import ShopifyOrderStaging


# Only collections naming physical product types. Marketing collections excluded.
PHYSICAL_COLLECTIONS = {
    "ornaments": ("ORNAMENT", "Đồ trang trí"),
    "mugs": ("MUG", "Cốc"),
    "t-shirts": ("SHIRT", "Áo thun"),
    "blanket": ("BLANKET", "Chăn"),
    "flower vases": ("FLOWER_VASE", "Bình hoa"),
    "suncatchers": ("SUNCATCHER", "Đồ hứng nắng"),
    "desk mat": ("DESK_MAT", "Tấm lót bàn"),
    "block signs": ("BLOCK_SIGN", "Biển trang trí"),
    "car accessories": ("CAR_ACCESSORY", "Phụ kiện ô tô"),
}

QUERY = """
query InspectOrderProducts($id: ID!) {
  order(id: $id) {
    id
    name
    lineItems(first: 100) {
      pageInfo { hasNextPage }
      nodes {
        id
        title
        sku
        product {
          id
          title
          productType
          category { id name }
          collections(first: 50) {
            pageInfo { hasNextPage }
            nodes { id title }
          }
        }
        variant { id sku }
      }
    }
  }
}
"""


def shown(value, limit=100):
    # Prevent untrusted Shopify text introducing terminal control sequences.
    value = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value or ""))
    return value.strip()[:limit]


class Command(BaseCommand):
    help = "Kiểm tra Product Type, Category, Collections và SKU từ Shopify (chỉ đọc)."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Ví dụ WIT1001")

    def handle(self, *args, **options):
        code = options["order"].strip().lstrip("#")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", code):
            raise CommandError("Mã đơn không hợp lệ; ví dụ --order WIT1001.")
        staging_order = ShopifyOrderStaging.objects.filter(
            order_name__iexact="#" + code
        ).first() or ShopifyOrderStaging.objects.filter(
            order_name__iexact=code
        ).first()
        if staging_order is None:
            raise CommandError(
                "Chưa có đơn trong staging. Dùng sync_shopify_order --order ... --save trước."
            )

        shop = os.getenv("SHOPIFY_SHOP", "").strip()
        client_id = os.getenv("SHOPIFY_CLIENT_ID", "").strip()
        client_secret = os.getenv("SHOPIFY_CLIENT_SECRET", "").strip()
        version = os.getenv("SHOPIFY_API_VERSION", "2026-10").strip()
        if not (shop.endswith(".myshopify.com") and client_id and client_secret):
            raise CommandError("Thiếu cấu hình Shopify trong .env.")
        try:
            auth = requests.post(
                f"https://{shop}/admin/oauth/access_token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                timeout=20,
            )
            if not auth.ok:
                raise CommandError(f"Không xác thực được Shopify (HTTP {auth.status_code}).")
            auth_data = auth.json()
            access_token = auth_data.get("access_token")
            if not access_token:
                raise CommandError("Không nhận được token từ Shopify.")
            scopes = {s.strip() for s in auth_data.get("scope", "").split(",") if s.strip()}
            missing = {"read_orders", "read_products"} - scopes
            if missing:
                raise CommandError(
                    "Ứng dụng chưa được cấp: " + ", ".join(sorted(missing)) +
                    ". Tạo version mới trong Shopify Dev Dashboard, yêu cầu thêm quyền "
                    "và phê duyệt/cài lại quyền trên cửa hàng."
                )
            response = requests.post(
                f"https://{shop}/admin/api/{version}/graphql.json",
                headers={
                    "X-Shopify-Access-Token": access_token,
                    "Content-Type": "application/json",
                },
                json={"query": QUERY, "variables": {"id": staging_order.shopify_order_gid}},
                timeout=30,
            )
            if not response.ok:
                raise CommandError(f"Không đọc được sản phẩm Shopify (HTTP {response.status_code}).")
            body = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise CommandError(
                "Có lỗi kết nối hoặc phản hồi Shopify. Không in token hay dữ liệu khách."
            ) from exc

        if body.get("errors"):
            raise CommandError(
                "Shopify trả lỗi GraphQL. Kiểm tra read_products và API version."
            )
        order = (body.get("data") or {}).get("order")
        if not order or order.get("id") != staging_order.shopify_order_gid:
            raise CommandError("Đơn không tồn tại trong phạm vi Shopify API.")
        lines = order.get("lineItems") or {}
        if (lines.get("pageInfo") or {}).get("hasNextPage"):
            raise CommandError("Đơn có hơn 100 dòng; không in báo cáo thiếu dữ liệu.")
        self.stdout.write(
            f"PHÂN LOẠI SẢN PHẨM – {shown(order.get('name'))} – CHỈ ĐỌC"
        )
        for line in lines.get("nodes") or []:
            product = line.get("product")
            self.stdout.write("\n• " + shown(line.get("title"), 150))
            self.stdout.write("  SKU đơn: " + shown(line.get("sku"), 70))
            if not product:
                self.stdout.write(
                    self.style.WARNING("  Không có tham chiếu Product; cần nhân viên đối chiếu.")
                )
                continue
            product_type = shown(product.get("productType"), 80) or "Trống"
            category = product.get("category") or {}
            self.stdout.write(f"  Shopify Product Type: {product_type}")
            self.stdout.write(
                "  Shopify Category: " + (shown(category.get("name"), 100) or "Chưa gán")
            )
            collection_connection = product.get("collections") or {}
            if (collection_connection.get("pageInfo") or {}).get("hasNextPage"):
                self.stdout.write(
                    self.style.WARNING("  Sản phẩm có hơn 50 collections; cần kiểm tra thêm.")
                )
                continue
            names = [
                shown(c.get("title"), 100) for c in collection_connection.get("nodes") or []
            ]
            self.stdout.write("  Collections: " + (", ".join(names) or "Không có"))
            suggestions = {
                PHYSICAL_COLLECTIONS[name.casefold()]
                for name in names if name.casefold() in PHYSICAL_COLLECTIONS
            }
            if len(suggestions) == 1:
                group_code, label = next(iter(suggestions))
                self.stdout.write(
                    self.style.SUCCESS(
                        f"  Danh mục POD đề xuất: {group_code} ({label}) – từ Collection."
                    )
                )
            elif not suggestions:
                self.stdout.write(
                    self.style.WARNING(
                        "  Chưa có Collection loại sản phẩm được ánh xạ; cần kiểm tra Product Category/Type."
                    )
                )
            else:
                self.stdout.write(
                    self.style.WARNING(
                        "  Nhiều Collections thuộc nhóm sản phẩm khác nhau; cần xác nhận thủ công."
                    )
                )
        self.stdout.write(
            "\nHoàn tất: Không tạo danh mục, không lưu database, không thay đổi Shopify."
        )
