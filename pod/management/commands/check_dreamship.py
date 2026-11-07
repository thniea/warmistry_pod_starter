"""Check Dreamship API credentials using a READ-ONLY request.

Usage:
    python manage.py check_dreamship

Only GET /v1/shops/?limit=1 is called. This command NEVER creates orders,
changes webhook subscriptions, prints keys, or modifies the Django database.
Store the key locally in the ignored .env file as DREAMSHIP_API_KEY=...
"""
import os

import requests
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Kiểm tra kết nối Dreamship bằng API Key, chỉ đọc và không in dữ liệu nhạy cảm."

    def handle(self, *args, **options):
        token = os.getenv("DREAMSHIP_API_KEY", "").strip()
        if not token:
            raise CommandError(
                "Chưa có DREAMSHIP_API_KEY trong .env. "
                "Chỉ lưu trên máy, không commit .env lên GitHub."
            )

        url = "https://api.dreamship.com/v1/shops/"
        try:
            response = requests.get(
                url,
                params={"limit": 1},
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
                timeout=20,
            )
        except requests.Timeout as exc:
            raise CommandError("Dreamship API hết thời gian chờ (20 giây).") from exc
        except requests.RequestException as exc:
            raise CommandError(
                "Không kết nối được Dreamship API. Kiểm tra Internet hoặc DNS."
            ) from exc

        if response.status_code in (401, 403):
            raise CommandError(
                f"Dreamship từ chối API Key hoặc quyền truy cập (HTTP {response.status_code})."
            )
        if not response.ok:
            raise CommandError(
                f"Dreamship API phản hồi HTTP {response.status_code}. "
                "Không hiển thị nội dung phản hồi để tránh lộ dữ liệu."
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise CommandError("Dreamship không trả JSON hợp lệ.") from exc

        if isinstance(data, list):
            returned = len(data)
        elif isinstance(data, dict):
            rows = data.get("results")
            if rows is None:
                rows = data.get("data")
            returned = len(rows) if isinstance(rows, list) else None
        else:
            raise CommandError("Định dạng dữ liệu Dreamship không được hỗ trợ.")

        self.stdout.write(self.style.SUCCESS("KẾT NỐI DREAMSHIP API THÀNH CÔNG (READ-ONLY)."))
        self.stdout.write("Endpoint: GET /v1/shops/?limit=1")
        if returned is not None:
            self.stdout.write(f"Số bản ghi shop trong trang trả về: {returned}")
        else:
            self.stdout.write("Đã nhận JSON; cấu trúc danh sách shop cần kiểm tra thêm.")
        self.stdout.write(
            "KHÔNG tạo đơn, KHÔNG thay đổi webhook, KHÔNG lưu database, KHÔNG in API Key."
        )
