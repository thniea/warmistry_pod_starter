"""Look up a Dreamship reference ID without creating an order.

Usage:
    python manage.py check_dreamship_reference --reference-id WARMISTRY-TEST-001

A zero-result response does NOT prove that Teeinblue did not submit the
same order under another reference. Never use it alone to authorize rerouting.
"""
import os
import re
import requests
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Tra cứu reference_id tại Dreamship, không tạo/hủy đơn."

    def add_arguments(self, parser):
        parser.add_argument("--reference-id", required=True)

    def handle(self, *args, **options):
        reference = options["reference_id"].strip()
        if not re.fullmatch(r"[A-Za-z0-9_#.:/-]{1,100}", reference):
            raise CommandError("reference_id không hợp lệ.")
        api_key = os.getenv("DREAMSHIP_API_KEY", "").strip()
        if not api_key:
            raise CommandError("Thiếu DREAMSHIP_API_KEY trong .env.")
        try:
            response = requests.get(
                "https://api.dreamship.com/v1/orders/",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Accept": "application/json",
                },
                params={"reference_id": reference, "limit": 20},
                timeout=20,
            )
        except requests.RequestException as exc:
            raise CommandError("Không kết nối được Dreamship.") from exc
        if not response.ok:
            raise CommandError(
                f"Dreamship API HTTP {response.status_code}. Không in response."
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise CommandError("Dreamship không trả JSON.") from exc
        if isinstance(payload, dict):
            records = payload.get("data")
            if not isinstance(records, list):
                records = payload.get("results")
        elif isinstance(payload, list):
            records = payload
        else:
            records = None
        if not isinstance(records, list):
            raise CommandError("Dreamship thay đổi định dạng danh sách đơn.")
        matches = [
            record for record in records
            if isinstance(record, dict)
            and str(record.get("reference_id", "")) == reference
        ]
        self.stdout.write(
            f"Dreamship trả {len(matches)} đơn khớp chính xác reference_id đã nhập."
        )
        if matches:
            states = sorted({
                str(record.get("status") or "UNKNOWN").upper()
                for record in matches
            })
            self.stdout.write("Trạng thái: " + ", ".join(states))
        self.stdout.write(
            self.style.WARNING(
                "Kết quả 0 KHÔNG chứng minh đơn chưa được Teeinblue gửi "
                "dưới reference_id khác. Không tự gửi lại!"
            )
        )
        self.stdout.write("KHÔNG tạo/hủy đơn, không ghi SQLite hay gửi email.")
