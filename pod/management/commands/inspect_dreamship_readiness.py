"""Dreamship readiness diagnostics using READ-ONLY endpoints only.

Usage:
    python manage.py inspect_dreamship_readiness

Calls GET shops, products, items, orders with limit=1. Prints status and
first-page counts only; never outputs order/customer/product contents,
API keys or webhook URLs. DOES NOT create test/production orders.
"""
import os

import requests
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Kiểm tra shop, sản phẩm và đơn Dreamship bằng API chỉ đọc."

    def handle(self, *args, **options):
        api_key = os.getenv("DREAMSHIP_API_KEY", "").strip()
        if not api_key:
            raise CommandError(
                "Thiếu DREAMSHIP_API_KEY trong .env. "
                "Không nhập API Key trực tiếp ở Terminal."
            )

        base = "https://api.dreamship.com/v1"
        endpoints = (
            ("Shops", "shops"),
            ("Products", "products"),
            ("Catalog items", "items"),
            ("Orders", "orders"),
        )
        session = requests.Session()
        session.headers.update({
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        })

        self.stdout.write("KIỂM TRA DREAMSHIP – CHỈ ĐỌC")
        for label, resource in endpoints:
            try:
                response = session.get(
                    f"{base}/{resource}/", params={"limit": 1}, timeout=20
                )
            except requests.Timeout:
                self.stdout.write(self.style.WARNING(
                    f"- {label}: timeout (20 giây)"
                ))
                continue
            except requests.RequestException:
                self.stdout.write(self.style.WARNING(
                    f"- {label}: lỗi kết nối"
                ))
                continue

            if response.status_code in (401, 403):
                self.stdout.write(self.style.WARNING(
                    f"- {label}: HTTP {response.status_code}, thiếu quyền hoặc API Key bị từ chối"
                ))
                continue
            if not response.ok:
                self.stdout.write(self.style.WARNING(
                    f"- {label}: HTTP {response.status_code}"
                ))
                continue
            try:
                obj = response.json()
            except ValueError:
                self.stdout.write(self.style.WARNING(
                    f"- {label}: phản hồi không phải JSON"
                ))
                continue

            if isinstance(obj, list):
                n = len(obj)
                self.stdout.write(
                    f"- {label}: HTTP 200 – {n} bản ghi ở trang đầu (limit=1)"
                )
            elif isinstance(obj, dict):
                data = obj.get("results")
                if data is None:
                    data = obj.get("data")
                if isinstance(data, list):
                    n = len(data)
                    total = obj.get("count")
                    suffix = (
                        f"; tổng theo API: {total}"
                        if isinstance(total, int) and total >= 0 else ""
                    )
                    self.stdout.write(
                        f"- {label}: HTTP 200 – {n} bản ghi ở trang đầu{suffix}"
                    )
                else:
                    self.stdout.write(
                        f"- {label}: HTTP 200 – JSON hợp lệ nhưng không nhận diện được danh sách"
                    )
            else:
                self.stdout.write(
                    f"- {label}: HTTP 200 – định dạng khác danh sách"
                )

        session.close()
        self.stdout.write(
            self.style.SUCCESS(
                "Hoàn tất. KHÔNG thay đổi Dreamship, Shopify hay database Django."
            )
        )
        self.stdout.write(
            "Lưu ý: 0 shop không đồng nghĩa với 0 đơn hay không thể tạo test_order. "
            "Cần kiểm tra mapping sản phẩm và payload trước khi POST."
        )
