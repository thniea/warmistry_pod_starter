"""Safely import one staged Shopify order with customer contact read automatically.

Usage:
  python manage.py import_shopify_auto --order WIT1001
  python manage.py import_shopify_auto --order WIT1001 --category-id 3 --save

- Read-only access to Shopify.
- Prints no customer names, email, phone or address.
- Dry run unless --save is provided.
- No production allocation, fulfillment, Shopify writes or outbound emails.
- For one-line orders, --category-id is an explicit catalogue classification;
  for multi-line orders, categories must match existing Product.sku entries.
"""
import os
from decimal import Decimal
import requests

from django.core.management.base import BaseCommand, CommandError
from django.core.exceptions import ValidationError
from django.db import transaction

from pod.models import CustomerOrder, OrderItem, OrderItemDesign, Product, ProductCategory
from shopify_staging.models import ShopifyOrderStaging
from shopify_staging.management.commands.import_shopify_to_pod import money, safe_design_url


ORDER_QUERY = """
query ImportOrder($id: ID!) {
  order(id: $id) {
    id
    name
    email
    phone
    shippingAddress {
      firstName lastName
      address1 address2 city province zip country phone
    }
    displayFinancialStatus
    displayFulfillmentStatus
    totalPriceSet { shopMoney { amount currencyCode } }
    lineItems(first: 100) {
      nodes {
        id title quantity
        originalUnitPriceSet { shopMoney { amount currencyCode } }
      }
      pageInfo { hasNextPage }
    }
  }
}
"""


def read_live_order(order_gid):
    shop = os.getenv("SHOPIFY_SHOP", "").strip()
    client_id = os.getenv("SHOPIFY_CLIENT_ID", "").strip()
    secret = os.getenv("SHOPIFY_CLIENT_SECRET", "").strip()
    version = os.getenv("SHOPIFY_API_VERSION", "2026-10").strip()
    if not (shop.endswith(".myshopify.com") and client_id and secret):
        raise CommandError("Chưa cấu hình Shopify trong file .env.")
    try:
        auth = requests.post(
            f"https://{shop}/admin/oauth/access_token",
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": secret,
            }, timeout=20,
        )
        if not auth.ok:
            raise CommandError(f"Không lấy được access token (HTTP {auth.status_code}).")
        token = auth.json().get("access_token")
        if not token:
            raise CommandError("Shopify không cấp access token.")
        response = requests.post(
            f"https://{shop}/admin/api/{version}/graphql.json",
            headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"},
            json={"query": ORDER_QUERY, "variables": {"id": order_gid}},
            timeout=30,
        )
        if not response.ok:
            raise CommandError(f"Shopify GraphQL HTTP {response.status_code}.")
        result = response.json()
    except (requests.RequestException, ValueError) as exc:
        # Never expose personal data or access tokens in exception strings.
        raise CommandError(f"Lỗi kết nối Shopify ({type(exc).__name__}).") from exc
    if result.get("errors"):
        raise CommandError("GraphQL từ chối một số trường; kiểm tra quyền dữ liệu khách trên Shopify.")
    found = (result.get("data") or {}).get("order")
    if not found or found.get("id") != order_gid:
        raise CommandError("Không tìm thấy đơn Shopify theo mã GID được lưu trong staging.")
    return found


def get_contact(order):
    shipping = order.get("shippingAddress") or {}
    name = " ".join(
        x.strip() for x in (shipping.get("firstName") or "", shipping.get("lastName") or "") if x.strip()
    )
    email = (order.get("email") or "").strip()
    address_parts = [
        shipping.get(key) for key in
        ("address1", "address2", "city", "province", "zip", "country")
    ]
    address = ", ".join(str(x).strip() for x in address_parts if x and str(x).strip())
    phone = (order.get("phone") or shipping.get("phone") or "").strip()
    if not (name and email and (shipping.get("address1") or "").strip()):
        raise CommandError(
            "Thiếu họ tên, email hoặc địa chỉ giao hàng từ Shopify. "
            "Không nhập dữ liệu giả; kiểm tra quyền Protected Customer Data."
        )
    if len(name) > 150:
        raise CommandError("Họ tên vượt giới hạn CustomerOrder.customer_name.")
    return name, email, address, phone


class Command(BaseCommand):
    help = "Nhập thông tin khách Shopify tự động từ staging sang POD; mặc định chỉ xem trước."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Mã đơn hiển thị, ví dụ WIT1001")
        parser.add_argument("--category-id", type=int, default=None,
                            help="ID loại sản phẩm được kiểm tra cho đơn CHỈ CÓ MỘT dòng")
        parser.add_argument("--save", action="store_true", help="Chủ động cho phép lưu SQLite")

    def handle(self, *args, **opts):
        code = opts["order"].strip().lstrip("#").upper()
        if not code or not code.replace("-", "").isalnum() or len(code) > 39:
            raise CommandError("Mã đơn không hợp lệ.")
        st = ShopifyOrderStaging.objects.filter(order_name__iexact="#" + code).first()
        if st is None:
            st = ShopifyOrderStaging.objects.filter(order_name__iexact=code).first()
        if st is None:
            raise CommandError(
                "Chưa có đơn trong staging. Chạy sync_shopify_order --order ... --save trước."
            )
        if CustomerOrder.objects.filter(shopify_order_gid=st.shopify_order_gid).exists():
            raise CommandError("Đơn đã có trong CustomerOrder; không tự nhập trùng.")
        if CustomerOrder.objects.filter(order_number=st.order_name).exists():
            raise CommandError("Mã đơn hiển thị trùng với đơn hiện có; không nhập.")

        live = read_live_order(st.shopify_order_gid)
        if live.get("name") != st.order_name:
            raise CommandError("Tên đơn trên Shopify và staging không khớp.")
        line_connection = live.get("lineItems") or {}
        if (line_connection.get("pageInfo") or {}).get("hasNextPage"):
            raise CommandError("Đơn có trên 100 dòng, chưa hỗ trợ phân trang.")
        lines = line_connection.get("nodes") or []
        staged = {x.shopify_line_gid: x for x in st.lines.all()}
        live_ids = [x.get("id") for x in lines]
        if not lines or len(staged) != len(lines) or set(staged) != set(live_ids):
            raise CommandError("Danh sách dòng hàng không khớp staging; hãy đồng bộ lại staging.")
        if opts["category_id"] is not None and len(lines) != 1:
            raise CommandError("--category-id chỉ dùng cho đơn có một dòng; đơn nhiều dòng phải ánh xạ sản phẩm.")

        name, email, address, phone = get_contact(live)
        total, currency = money((live.get("totalPriceSet") or {}).get("shopMoney"))
        if total.as_tuple().exponent < -2 or total >= Decimal("1000000000000"):
            raise CommandError("Tổng tiền vượt giới hạn kiểu dữ liệu hiện tại.")
        if len(st.order_name) > 40:
            raise CommandError("Mã đơn dài hơn giới hạn CustomerOrder.order_number.")

        selections = []
        for line in lines:
            stage_line = staged[line["id"]]
            if stage_line.product_title != line.get("title") or stage_line.quantity != line.get("quantity"):
                raise CommandError("Dòng hàng thay đổi so với staging; hãy đồng bộ lại staging.")
            quantity = line.get("quantity")
            if not isinstance(quantity, int) or quantity <= 0:
                raise CommandError("Số lượng phải là số nguyên lớn hơn 0.")
            if len(stage_line.product_title) > 200:
                raise CommandError("Tên sản phẩm dài hơn giới hạn model.")
            unit, _ = money((line.get("originalUnitPriceSet") or {}).get("shopMoney"), currency)
            if unit.as_tuple().exponent < -2 or unit >= Decimal("10000000000"):
                raise CommandError("Đơn giá vượt giới hạn kiểu dữ liệu.")
            design_url = safe_design_url(stage_line.design_url)
            preview_url = safe_design_url(stage_line.customization_image_url)

            product = None
            if stage_line.fulfilled_sku:
                product = Product.objects.filter(sku=stage_line.fulfilled_sku).select_related("category").first()
            category = product.category if product else None
            if opts["category_id"] is not None:
                category = ProductCategory.objects.filter(pk=opts["category_id"]).first()
                if category is None:
                    raise CommandError("Không tồn tại --category-id trong Django Admin.")
                if product and product.category_id != category.id:
                    raise CommandError("Danh mục chỉ định khác danh mục của SKU đã ánh xạ; dừng để kiểm tra.")
            if category is None:
                raise CommandError(
                    "Chưa phân loại được sản phẩm. Hãy tạo Product và SKU liên kết đúng danh mục, "
                    "hoặc dùng --category-id cho đơn chỉ có một dòng. Không tự đoán danh mục."
                )
            selections.append((stage_line, product, category, unit, design_url, preview_url))

        operational_status = (
            "Imported_History" if live.get("displayFulfillmentStatus") == "FULFILLED"
            else "Imported_Review"
        )
        self.stdout.write(f"Đơn: {st.order_name} | {len(selections)} dòng | {total} {currency}")
        self.stdout.write(f"Trạng thái: {operational_status}")
        self.stdout.write("Họ tên / Email / Địa chỉ: Có dữ liệu từ Shopify (không hiển thị giá trị)")
        self.stdout.write(f"Số điện thoại: {'Có' if phone else 'Thiếu hoặc chưa được cấp quyền'}")
        self.stdout.write(
            "Lưu ý: Model CustomerOrder hiện chưa có cột số điện thoại, "
            "nên lệnh này CHƯA lưu điện thoại."
        )
        for st_line, product, category, unit, design_url, preview_url in selections:
            self.stdout.write(
                f" • {st_line.product_title} x{st_line.quantity} | Danh mục: {category.name} "
                f"| Thiết kế: {'Có link' if design_url else 'Chưa có link'}"
            )
        if not opts["save"]:
            self.stdout.write(self.style.WARNING("DRY RUN – chưa lưu database. Dùng --save khi đã kiểm tra."))
            return

        with transaction.atomic():
            if CustomerOrder.objects.filter(shopify_order_gid=st.shopify_order_gid).exists():
                raise CommandError("Đã tồn tại mã Shopify Order; không lưu trùng.")
            obj = CustomerOrder(
                order_number=st.order_name,
                shopify_order_gid=st.shopify_order_gid,
                customer_name=name,
                customer_email=email,
                shipping_address=address,
                total_amount=total,
                currency_code=currency,
                financial_status=live.get("displayFinancialStatus") or "UNKNOWN",
                order_status=operational_status,
            )
            try:
                obj.full_clean()
                obj.save()
                for st_line, product, category, unit, design_url, preview_url in selections:
                    item = OrderItem(
                        order=obj,
                        shopify_line_item_gid=st_line.shopify_line_gid,
                        product=product,
                        product_name=st_line.product_title,
                        category=category,
                        quantity=st_line.quantity,
                        unit_price=unit,
                    )
                    item.full_clean()
                    item.save()
                    design = OrderItemDesign(
                        item=item, file_url=design_url, preview_url=preview_url,
                        confirmed=False, file_valid=False,
                    )
                    design.full_clean()
                    design.save()
            except ValidationError as exc:
                # Model validation can include customer fields; do not echo them.
                raise CommandError("Dữ liệu không hợp lệ; transaction đã hoàn tác. Không in thông tin khách.") from exc

        self.stdout.write(self.style.SUCCESS(
            f"Đã lưu {st.order_name} với {len(selections)} dòng; thiết kế chờ xác minh."
        ))
        self.stdout.write(
            "Không tạo phân bổ xưởng, Fulfillment, tracking hoặc email; không thay đổi Shopify."
        )
