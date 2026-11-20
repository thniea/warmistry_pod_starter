"""Safely import one selected Shopify order into local STAGING tables only.

Reads Shopify (read_orders); does not change Shopify, customer data or POD Fulfillment.
Default = dry run. Use --save to explicitly write local snapshots.
"""
import os

import requests
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging


QUERY = """
query ($search: String!) {
  orders(first: 10, query: $search) {
    nodes {
      id
      name
      test
      displayFinancialStatus
      displayFulfillmentStatus
      lineItems(first: 100) {
        nodes {
          id
          title
          sku
          variantTitle
          quantity
          customAttributes { key value }
        }
        pageInfo { hasNextPage }
      }
    }
  }
}
"""


class Command(BaseCommand):
    help = 'Đọc 1 đơn Shopify; --save chỉ lưu bản sao kiểm thử vào SQLite (không tạo Fulfillment)'

    def add_arguments(self, parser):
        parser.add_argument('--order', required=True, help='Mã đơn, ví dụ WIT1001')
        parser.add_argument('--test-only', action='store_true', help='Chỉ đồng bộ đơn Shopify được đánh dấu test')
        parser.add_argument('--save', action='store_true', help='Cho phép lưu bản sao vào database Django')

    def handle(self, *args, **opts):
        requested = opts['order'].strip().lstrip('#').upper()
        if not requested or not requested.replace('-', '').isalnum():
            raise CommandError('Mã đơn không hợp lệ; hãy dùng dạng WIT1001.')
        shop = os.getenv('SHOPIFY_SHOP', '').strip()
        client_id = os.getenv('SHOPIFY_CLIENT_ID', '').strip()
        secret = os.getenv('SHOPIFY_CLIENT_SECRET', '').strip()
        version = os.getenv('SHOPIFY_API_VERSION', '2026-10').strip()
        if not (shop.endswith('.myshopify.com') and client_id and secret):
            raise CommandError('Thiếu SHOPIFY_SHOP/CLIENT_ID/CLIENT_SECRET trong .env')

        try:
            auth = requests.post(
                f'https://{shop}/admin/oauth/access_token',
                data={'grant_type': 'client_credentials', 'client_id': client_id, 'client_secret': secret},
                timeout=20,
            )
            if not auth.ok:
                raise CommandError(f'Lỗi xác thực Shopify HTTP {auth.status_code}; kiểm tra quyền app.')
            token = auth.json().get('access_token')
            if not token:
                raise CommandError('Shopify không trả access_token.')
            res = requests.post(
                f'https://{shop}/admin/api/{version}/graphql.json',
                headers={'X-Shopify-Access-Token': token, 'Content-Type': 'application/json'},
                json={'query': QUERY, 'variables': {'search': f'name:{requested}'}},
                timeout=30,
            )
            if not res.ok:
                raise CommandError(f'Không đọc được đơn Shopify HTTP {res.status_code}.')
            body = res.json()
        except (requests.RequestException, ValueError) as exc:
            raise CommandError(f'Lỗi kết nối/đọc JSON: {type(exc).__name__}') from exc

        if body.get('errors'):
            short = '; '.join(str(e.get('message', 'API error'))[:180] for e in body['errors'][:3])
            raise CommandError('Shopify GraphQL trả lỗi: ' + short)
        matches = (((body.get('data') or {}).get('orders') or {}).get('nodes') or [])
        matches = [o for o in matches if str(o.get('name', '')).lstrip('#').upper() == requested]
        if len(matches) != 1:
            raise CommandError(f'Tìm thấy {len(matches)} đơn trùng chính xác mã {requested}; không lưu để tránh nhầm.')
        order = matches[0]
        if opts['test_only'] and order.get('test') is not True:
            raise CommandError('Shopify không đánh dấu đơn này là test. Không lưu.')
        items = order.get('lineItems') or {}
        if (items.get('pageInfo') or {}).get('hasNextPage'):
            raise CommandError('Đơn có trên 100 dòng; chưa hỗ trợ phân trang, không lưu một phần dữ liệu.')
        lines = items.get('nodes') or []
        if not lines:
            raise CommandError('Đơn không có dòng sản phẩm, không nhập.')
        if not order.get('id') or any(not l.get('id') for l in lines):
            raise CommandError('Thiếu mã định danh Shopify, không nhập.')

        self.stdout.write(f"Đơn: {order.get('name')} | Thanh toán: {order.get('displayFinancialStatus')} "
                          f"| Fulfillment: {order.get('displayFulfillmentStatus')}")
        self.stdout.write(f'Số dòng: {len(lines)}')
        payloads = []
        for line in lines:
            attrs = {v.get('key'): v.get('value') or '' for v in (line.get('customAttributes') or []) if v.get('key')}
            design_url = next((val for key, val in attrs.items() if key.startswith('_tib_design_link') and val), '')
            payloads.append((line, attrs, design_url))
            self.stdout.write(f"  - {line.get('title')} x{line.get('quantity')} | Có design link: {'CÓ' if design_url else 'KHÔNG'}")
        if not opts['save']:
            self.stdout.write(self.style.WARNING('CHỈ XEM TRƯỚC: chưa lưu database. Thêm --save để lưu bản sao.'))
            return

        with transaction.atomic():
            local_order, created = ShopifyOrderStaging.objects.update_or_create(
                shopify_order_gid=order['id'],
                defaults={
                    'order_name': order['name'],
                    'financial_status': order.get('displayFinancialStatus') or '',
                    'fulfillment_status': order.get('displayFulfillmentStatus') or '',
                },
            )
            for line, attrs, design_url in payloads:
                ShopifyLineStaging.objects.update_or_create(
                    shopify_line_gid=line['id'],
                    defaults={
                        'order': local_order,
                        'product_title': line.get('title', ''),
                        'quantity': line.get('quantity') or 0,
                        'customization_id': attrs.get('_customization_id', ''),
                        'shopify_sku': line.get('sku') or '',
                        'variant_title': line.get('variantTitle') or '',
                        'fulfilled_sku': attrs.get('_tib_fulfilled_sku', ''),
                        'customization_image_url': attrs.get('_customization_image', ''),
                        'design_url': design_url,
                    },
                )
        self.stdout.write(self.style.SUCCESS(
            f"ĐÃ LƯU {'mới' if created else 'cập nhật'} {order['name']} và {len(lines)} dòng vào bảng KIỂM THỬ."
        ))
        self.stdout.write('Không tạo CustomerOrder vận hành, không gửi xưởng, không sửa Shopify.')
