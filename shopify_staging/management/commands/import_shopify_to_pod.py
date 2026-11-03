"""Import an explicitly selected staged Shopify order into POD tables after human review.

Safety:
- Dry-run by default; --save is deliberately interactive.
- Shopify API calls are READ-ONLY; customer PII is not requested through the API.
- Missing business fields (category, customer name/email/address) must be supplied by
  an authorized operator; no fictional placeholders or category guesses.
- No AllocationDecision, FulfillmentOrder, ShipmentTracking, email or Shopify writes.
- Duplicate import is refused; re-running the same order cannot create duplicates.
- Only run with merchant permission; prefer a test order for the first execution.
"""
import os
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import requests
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from pod.models import CustomerOrder, OrderItem, OrderItemDesign, ProductCategory
from shopify_staging.models import ShopifyOrderStaging


ORDER_QUERY = """
query ($id: ID!) {
  order(id: $id) {
    id
    name
    displayFinancialStatus
    displayFulfillmentStatus
    totalPriceSet { shopMoney { amount currencyCode } }
    lineItems(first: 100) {
      nodes {
        id
        title
        quantity
        originalUnitPriceSet { shopMoney { amount currencyCode } }
      }
      pageInfo { hasNextPage }
    }
  }
}
"""


def shopify_api_order(order_gid):
    shop = os.getenv('SHOPIFY_SHOP', '').strip()
    client_id = os.getenv('SHOPIFY_CLIENT_ID', '').strip()
    client_secret = os.getenv('SHOPIFY_CLIENT_SECRET', '').strip()
    version = os.getenv('SHOPIFY_API_VERSION', '2026-10').strip()
    if not (shop.endswith('.myshopify.com') and client_id and client_secret):
        raise CommandError('Thiếu cấu hình Shopify trong .env.')
    try:
        r = requests.post(
            f'https://{shop}/admin/oauth/access_token',
            data={'grant_type': 'client_credentials', 'client_id': client_id, 'client_secret': client_secret},
            timeout=20,
        )
        if not r.ok:
            raise CommandError(f'Không lấy được Shopify token: HTTP {r.status_code}.')
        token = r.json().get('access_token')
        if not token:
            raise CommandError('Shopify không trả access token.')
        r = requests.post(
            f'https://{shop}/admin/api/{version}/graphql.json',
            headers={'X-Shopify-Access-Token': token, 'Content-Type': 'application/json'},
            json={'query': ORDER_QUERY, 'variables': {'id': order_gid}},
            timeout=30,
        )
        if not r.ok:
            raise CommandError(f'Không đọc được Shopify Order: HTTP {r.status_code}.')
        body = r.json()
    except (requests.RequestException, ValueError) as exc:
        raise CommandError(f'Lỗi kết nối Shopify ({type(exc).__name__}).') from exc
    if body.get('errors'):
        messages = '; '.join(str(x.get('message', 'GraphQL error'))[:140] for x in body['errors'][:3])
        raise CommandError('Shopify trả lỗi GraphQL: ' + messages)
    order = (body.get('data') or {}).get('order')
    if not order or order.get('id') != order_gid:
        raise CommandError('Không tìm thấy Shopify Order GID tương ứng.')
    return order


def money(raw, expected_currency=None):
    if not isinstance(raw, dict):
        raise CommandError('Shopify thiếu dữ liệu tiền tệ.')
    currency = raw.get('currencyCode', '')
    if not currency or (expected_currency and currency != expected_currency):
        raise CommandError('Đơn có thông tin tiền tệ thiếu hoặc không nhất quán.')
    try:
        amount = Decimal(str(raw['amount']))
    except (InvalidOperation, TypeError, KeyError) as exc:
        raise CommandError('Giá tiền Shopify không hợp lệ.') from exc
    if not amount.is_finite() or amount < 0:
        raise CommandError('Giá tiền Shopify âm hoặc không hữu hạn.')
    return amount, currency


def safe_design_url(url, max_length=1000):
    if not url:
        return ''
    if len(url) > max_length:
        raise CommandError(f'URL thiết kế dài hơn giới hạn {max_length} ký tự của ERD hiện tại.')
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.netloc or parts.username or parts.password:
        raise CommandError('URL thiết kế không phải HTTPS hợp lệ.')
    return url


class Command(BaseCommand):
    help = 'Xem trước/nhập thủ công an toàn đơn Shopify từ staging vào POD; mặc định KHÔNG lưu.'

    def add_arguments(self, parser):
        parser.add_argument('--order', required=True, help='Ví dụ WIT1001')
        parser.add_argument('--save', action='store_true', help='Nhập thật vào DB POD sau xác nhận tương tác')

    def handle(self, *args, **opts):
        order_code = opts['order'].strip().lstrip('#').upper()
        if not order_code or not order_code.replace('-', '').isalnum():
            raise CommandError('Mã đơn không hợp lệ.')
        matched = list(ShopifyOrderStaging.objects.filter(order_name__iexact='#' + order_code))
        if not matched:
            matched = list(ShopifyOrderStaging.objects.filter(order_name__iexact=order_code))
        if len(matched) != 1:
            raise CommandError('Chưa thấy đúng một đơn trong STAGING. Hãy chạy sync_shopify_order --order ... --save.')
        st = matched[0]
        if CustomerOrder.objects.filter(shopify_order_gid=st.shopify_order_gid).exists():
            raise CommandError('Đơn đã tồn tại ở CustomerOrder. Không nhập lại để tránh tạo trùng.')
        if CustomerOrder.objects.filter(order_number=st.order_name).exists():
            raise CommandError('Mã hiển thị đã có trong CustomerOrder; cần kiểm tra trùng đơn thủ công.')

        live = shopify_api_order(st.shopify_order_gid)
        if live.get('name') != st.order_name:
            raise CommandError('Tên đơn từ Shopify không khớp STAGING; đồng bộ lại trước.')
        li = live.get('lineItems') or {}
        if (li.get('pageInfo') or {}).get('hasNextPage'):
            raise CommandError('Đơn có >100 dòng; chưa hỗ trợ phân trang; không nhập một phần.')
        lines = li.get('nodes') or []
        st_lines = {x.shopify_line_gid: x for x in st.lines.all()}
        if not lines or len(st_lines) != len(lines) or set(st_lines) != {x.get('id') for x in lines}:
            raise CommandError('Dòng hàng Shopify và STAGING chưa trùng nhau. Chạy lại sync_shopify_order --save.')

        total, currency = money((live.get('totalPriceSet') or {}).get('shopMoney'))
        if total.as_tuple().exponent < -2 or total >= Decimal('1000000000000'):
            raise CommandError('Tổng tiền vượt độ chính xác của CustomerOrder.total_amount hiện tại.')
        if len(st.order_name) > 40:
            raise CommandError('Tên đơn vượt quá giới hạn CustomerOrder.order_number.')
        catalog = list(ProductCategory.objects.order_by('id'))
        if not catalog:
            raise CommandError('Chưa có ProductCategory. Hãy tạo loại sản phẩm trong Django Admin.')
        verified = []
        for line in lines:
            st_line = st_lines[line['id']]
            if line.get('title') != st_line.product_title or line.get('quantity') != st_line.quantity:
                raise CommandError('Tên/số lượng khác STAGING; cần đồng bộ lại trước.')
            if not (isinstance(line['quantity'], int) and line['quantity'] > 0):
                raise CommandError('Số lượng dòng hàng phải là số nguyên dương.')
            if len(st_line.product_title) > 200:
                raise CommandError('Tên sản phẩm vượt giới hạn OrderItem.product_name.')
            unit, unit_currency = money((line.get('originalUnitPriceSet') or {}).get('shopMoney'), currency)
            if unit.as_tuple().exponent < -2 or unit >= Decimal('10000000000'):
                raise CommandError('Đơn giá vượt độ chính xác OrderItem.unit_price.')
            design_url = safe_design_url(st_line.design_url)
            preview_url = safe_design_url(st_line.customization_image_url)
            verified.append((st_line, unit, design_url, preview_url))

        self.stdout.write('\nKIỂM TRA DỮ LIỆU SHOPIFY → POD')
        self.stdout.write(f'Đơn: {st.order_name} | Tổng: {total} {currency}')
        self.stdout.write(f'Thanh toán: {live.get("displayFinancialStatus")} | Fulfillment: {live.get("displayFulfillmentStatus")}')
        for st_line, unit, url, _ in verified:
            self.stdout.write(f' • {st_line.product_title} | SL {st_line.quantity} | Giá gốc {unit} {currency} | link thiết kế: {"Có" if url else "Chưa có"}')
        self.stdout.write('Điều kiện chưa nằm trong staging: tên/email/địa chỉ khách và phân loại sản phẩm.')
        self.stdout.write('Giá dòng là GIÁ GỐC trước chiết khấu; tổng đơn là tổng từ Shopify, không suy ra bằng cộng giá dòng.')
        if not opts['save']:
            self.stdout.write(self.style.WARNING('DRY RUN: chưa lưu CustomerOrder/OrderItem/OrderItemDesign.'))
            self.stdout.write('Nếu được phép nhập thông tin khách thật, chạy lại với --save (nhập bằng lời nhắc).')
            return

        if not hasattr(CustomerOrder, 'currency_code'):
            raise CommandError('Chưa bổ sung currency_code vào CustomerOrder và chạy migration. Xem HUONG_DAN.txt.')
        self.stdout.write(self.style.WARNING(
            'LƯU Ý: Chỉ tiếp tục nếu bạn có quyền xử lý thông tin khách tại cửa hàng. '
            'Ưu tiên đơn thử nghiệm của nhóm; không chụp màn hình terminal có dữ liệu khách.'
        ))
        if input('Nhập chính xác NHAP để tiếp tục: ').strip() != 'NHAP':
            self.stdout.write('Đã hủy. Không thay đổi database.'); return
        name = input('Họ tên từ Shopify Admin (không dùng tên giả cho đơn thật): ').strip()
        email = input('Email khách theo Shopify Admin: ').strip()
        address = input('Địa chỉ giao hàng của đơn (một dòng): ').strip()
        if not all((name, email, address)):
            raise CommandError('Thiếu thông tin khách. Không lưu.')
        if len(name) > 150:
            raise CommandError('Họ tên dài hơn 150 ký tự. Không lưu.')

        categories = {}
        self.stdout.write('Danh mục có sẵn: ' + ', '.join(f'{x.id}:{x.name}' for x in catalog))
        for st_line, *_ in verified:
            selected = input(f'Chọn ID danh mục cho "{st_line.product_title}": ').strip()
            try:
                category = next(x for x in catalog if str(x.id) == selected)
            except StopIteration as exc:
                raise CommandError('Danh mục không tồn tại. Tạo/sửa trong Admin rồi chạy lại.') from exc
            categories[st_line.shopify_line_gid] = category

        operational_status = 'Imported_History' if live.get('displayFulfillmentStatus') == 'FULFILLED' else 'Imported_Review'
        order_obj = CustomerOrder(
            order_number=st.order_name, shopify_order_gid=st.shopify_order_gid,
            customer_name=name, customer_email=email, shipping_address=address,
            total_amount=total, currency_code=currency,
            financial_status=live.get('displayFinancialStatus') or 'UNKNOWN',
            order_status=operational_status,
        )
        try:
            order_obj.full_clean()
        except ValidationError as exc:
            raise CommandError('Thông tin đơn không hợp lệ (kiểm tra email, địa chỉ, tổng tiền). ' + str(exc)) from exc

        with transaction.atomic():
            if CustomerOrder.objects.filter(shopify_order_gid=st.shopify_order_gid).exists():
                raise CommandError('Đã tồn tại CustomerOrder với mã Shopify này; hủy để tránh trùng.')
            order_obj.save()
            for st_line, unit, design_url, preview_url in verified:
                item = OrderItem(
                    order=order_obj, shopify_line_item_gid=st_line.shopify_line_gid,
                    product_name=st_line.product_title, category=categories[st_line.shopify_line_gid],
                    quantity=st_line.quantity, unit_price=unit,
                )
                item.full_clean()
                item.save()
                design = OrderItemDesign(
                    item=item, file_url=design_url, preview_url=preview_url,
                    confirmed=False, file_valid=False,
                )
                design.full_clean()
                design.save()
        self.stdout.write(self.style.SUCCESS(
            f'Đã tạo CustomerOrder {st.order_name}, {len(verified)} OrderItem, {len(verified)} Design (chờ xác minh).'
        ))
        self.stdout.write(f'Trạng thái nghiệp vụ: {operational_status}. Không tạo Fulfillment/Email/Tracking, không thay đổi Shopify.')
