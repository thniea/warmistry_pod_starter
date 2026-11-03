"""Read-only Shopify check: show whether order contact fields are accessible.

Nothing is stored in Django and no personal data is printed.
Run: python manage.py check_shopify_pii_access --order WIT1001
"""
import os
import re

import requests
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Kiểm tra quyền đọc thông tin khách từ Shopify (không lưu, không in PII)"

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Mã đơn Shopify, ví dụ WIT1001")

    def handle(self, *args, **options):
        code = options["order"].strip().lstrip("#")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", code):
            raise CommandError("Mã đơn không hợp lệ. Ví dụ: --order WIT1001")

        shop = os.getenv("SHOPIFY_SHOP", "").strip()
        client_id = os.getenv("SHOPIFY_CLIENT_ID", "").strip()
        client_secret = os.getenv("SHOPIFY_CLIENT_SECRET", "").strip()
        version = os.getenv("SHOPIFY_API_VERSION", "2026-10").strip()

        if not (shop.endswith(".myshopify.com") and client_id and client_secret):
            raise CommandError("Hãy cấu hình SHOPIFY_SHOP, SHOPIFY_CLIENT_ID và SHOPIFY_CLIENT_SECRET trong .env.")

        token_url = f"https://{shop}/admin/oauth/access_token"
        api_url = f"https://{shop}/admin/api/{version}/graphql.json"
        try:
            token_response = requests.post(
                token_url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                timeout=20,
            )
            token_response.raise_for_status()
            token = token_response.json().get("access_token")
            if not token:
                raise CommandError("Shopify không cấp access token; kiểm tra quyền ứng dụng.")

            query = """
                query OrderContactAccess($filter: String!) {
                  orders(first: 10, query: $filter) {
                    nodes {
                      name
                      email
                      phone
                      shippingAddress {
                        firstName
                        lastName
                        address1
                        address2
                        city
                        province
                        country
                        zip
                        phone
                      }
                    }
                  }
                }
            """
            headers = {
                "X-Shopify-Access-Token": token,
                "Content-Type": "application/json",
            }
            found = None
            field_warnings = False

            for search in (f"name:#{code}", f"name:{code}"):
                response = requests.post(
                    api_url,
                    headers=headers,
                    json={"query": query, "variables": {"filter": search}},
                    timeout=20,
                )
                response.raise_for_status()
                payload = response.json()

                if payload.get("errors"):
                    field_warnings = True
                data = payload.get("data") or {}
                collection = data.get("orders") or {}
                for order in collection.get("nodes") or []:
                    if str(order.get("name", "")).lstrip("#").upper() == code.upper():
                        found = order
                        break
                if found is not None:
                    break

            if found is None:
                raise CommandError(
                    "Không tìm thấy đơn trong phạm vi API được cấp. Kiểm tra mã đơn, "
                    "quyền read_orders và giới hạn truy cập đơn cũ."
                )

            shipping = found.get("shippingAddress") or {}
            name_available = bool(
                (shipping.get("firstName") or "").strip()
                or (shipping.get("lastName") or "").strip()
            )
            email_available = bool((found.get("email") or "").strip())
            phone_available = bool(
                (found.get("phone") or "").strip()
                or (shipping.get("phone") or "").strip()
            )
            address_available = bool(
                (shipping.get("address1") or "").strip()
                or (shipping.get("address2") or "").strip()
            )

            self.stdout.write(f"KIỂM TRA THÔNG TIN ĐƠN #{code} (CHỈ ĐỌC)")
            for label, available in [
                ("Họ tên người nhận", name_available),
                ("Email của đơn", email_available),
                ("Số điện thoại", phone_available),
                ("Địa chỉ giao hàng", address_available),
            ]:
                self.stdout.write(f"- {label}: {'Có dữ liệu' if available else 'Không có / chưa được cấp quyền'}")
            if field_warnings:
                self.stdout.write(
                    self.style.WARNING(
                        "Shopify có cảnh báo GraphQL; một số trường có thể bị giới hạn quyền."
                    )
                )
            self.stdout.write(
                self.style.SUCCESS(
                    "Hoàn tất: KHÔNG lưu database, KHÔNG gửi dữ liệu đi và KHÔNG thay đổi Shopify."
                )
            )

        except requests.RequestException as exc:
            raise CommandError(
                "Không kết nối được Shopify hoặc API từ chối yêu cầu. "
                "Kiểm tra cấu hình ứng dụng và kết nối Internet."
            ) from exc
        except (KeyError, ValueError) as exc:
            raise CommandError("Shopify trả về dữ liệu không đúng định dạng.") from exc
