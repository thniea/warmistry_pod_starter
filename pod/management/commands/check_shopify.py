"""Optional read-only probe of Shopify Orders. Does NOT save or change any order."""
import os
import requests
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Kiểm tra API Shopify chỉ đọc (không lưu dữ liệu đơn hàng)'

    def handle(self, *args, **kwargs):
        shop = os.getenv('SHOPIFY_SHOP', '').strip()
        client_id = os.getenv('SHOPIFY_CLIENT_ID', '').strip()
        secret = os.getenv('SHOPIFY_CLIENT_SECRET', '').strip()
        version = os.getenv('SHOPIFY_API_VERSION', '2026-10').strip()
        if not (shop.endswith('.myshopify.com') and client_id and secret):
            raise CommandError('Cấu hình SHOPIFY_SHOP, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET trong .env trước.')
        try:
            response = requests.post(
                f'https://{shop}/admin/oauth/access_token',
                data={'grant_type': 'client_credentials', 'client_id': client_id, 'client_secret': secret},
                timeout=20,
            )
            response.raise_for_status()
            token = response.json()['access_token']
            query = '''query { orders(first: 3) { nodes { id name displayFinancialStatus
              lineItems(first: 20) { nodes { id title quantity customAttributes { key value } } }
            } } }'''
            response = requests.post(
                f'https://{shop}/admin/api/{version}/graphql.json',
                headers={'X-Shopify-Access-Token': token, 'Content-Type': 'application/json'},
                json={'query': query}, timeout=20,
            )
            response.raise_for_status()
            data = response.json()
            if data.get('errors'):
                raise CommandError(str(data['errors']))
            orders = (data.get('data') or {}).get('orders', {}).get('nodes', [])
            for order in orders:
                lines = order.get('lineItems', {}).get('nodes', [])
                self.stdout.write(
                    f"{order.get('name')} – {order.get('displayFinancialStatus')} – {len(lines)} dòng"
                )
                for line in lines:
                    # Print property names only: no customer PII or design URLs.
                    names = [x.get('key') for x in line.get('customAttributes', [])]
                    self.stdout.write(f"  • {line.get('title')} x{line.get('quantity')} | trường tùy biến: {names}")
            self.stdout.write(self.style.SUCCESS(f'Đã đọc {len(orders)} đơn Shopify, KHÔNG thay đổi dữ liệu.'))
        except requests.RequestException as exc:
            raise CommandError(f'Không gọi được Shopify API: {exc}') from exc
        except (KeyError, ValueError) as exc:
            raise CommandError(f'Phản hồi Shopify chưa đúng định dạng: {exc}') from exc
