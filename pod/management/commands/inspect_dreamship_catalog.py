"""Read-only Dreamship catalog inspection: find items and inspect variants.

Usage:
  python manage.py inspect_dreamship_catalog --keyword ornament
  python manage.py inspect_dreamship_catalog --item-id 123

No POST, no order creation, no customer data, no database writes.
"""
import os
import re

import requests
from django.core.management.base import BaseCommand, CommandError


def safe(value, length=100):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value or "")).strip()[:length]


def unwrap_list(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("data", "results"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return None


class Command(BaseCommand):
    help = "Tìm Catalog Item / Item Variant / Print Area Dreamship (chỉ đọc)."

    def add_arguments(self, parser):
        parser.add_argument("--keyword", default="ornament", help="Từ khóa tên Catalog Item")
        parser.add_argument("--max-pages", type=int, default=3, help="Tối đa 1–10 trang, mỗi trang 100 mục")
        parser.add_argument("--item-id", type=int, default=None, help="ID Item để xem variants/print areas")

    def handle(self, *args, **options):
        key = os.getenv("DREAMSHIP_API_KEY", "").strip()
        if not key:
            raise CommandError("Thiếu DREAMSHIP_API_KEY trong .env.")
        max_pages = options["max_pages"]
        if max_pages < 1 or max_pages > 10:
            raise CommandError("--max-pages phải từ 1 đến 10.")
        item_id = options["item_id"]
        if item_id is not None and item_id < 1:
            raise CommandError("--item-id phải là số nguyên dương.")

        session = requests.Session()
        session.headers.update({
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
        })

        def get_json(path, params=None):
            try:
                response = session.get(
                    "https://api.dreamship.com/v1/" + path, params=params, timeout=25
                )
            except requests.Timeout as exc:
                raise CommandError("Dreamship API hết thời gian chờ.") from exc
            except requests.RequestException as exc:
                raise CommandError("Không kết nối được Dreamship API.") from exc
            if not response.ok:
                raise CommandError(
                    f"Dreamship API trả HTTP {response.status_code}. "
                    "Không hiển thị response để bảo vệ thông tin tài khoản."
                )
            try:
                return response.json()
            except ValueError as exc:
                raise CommandError("Dreamship không trả về JSON hợp lệ.") from exc

        if item_id is not None:
            data = get_json(f"items/{item_id}/")
            if isinstance(data, dict) and isinstance(data.get("data"), dict):
                data = data["data"]
            if not isinstance(data, dict):
                raise CommandError("Dreamship trả cấu trúc Catalog Item không nhận diện được.")
            self.stdout.write(f"CATALOG ITEM: {safe(data.get('name') or data.get('title'))}")
            self.stdout.write(f"ID: {safe(data.get('id'))}")
            variants = data.get("item_variants") or []
            areas = data.get("print_areas") or []
            if not isinstance(variants, list) or not isinstance(areas, list):
                raise CommandError("Không nhận diện được variants/print areas.")
            self.stdout.write(f"Số item variants trong phản hồi: {len(variants)}")
            for variant in variants[:20]:
                if not isinstance(variant, dict):
                    continue
                color = variant.get("color")
                size = variant.get("size")
                color = safe(color.get("name") if isinstance(color, dict) else color, 40)
                size = safe(size.get("name") if isinstance(size, dict) else size, 40)
                options = variant.get("option_values") or []
                opts = ", ".join(
                    safe(f"{x.get('option')}: {x.get('value')}", 70)
                    for x in options[:5] if isinstance(x, dict)
                ) if isinstance(options, list) else ""
                self.stdout.write(
                    f"  Variant ID: {safe(variant.get('id'))} | "
                    f"Color: {color or '-'} | Size: {size or '-'} | Options: {opts or '-'}"
                )
            if len(variants) > 20:
                self.stdout.write("Chỉ hiển thị 20 variants đầu.")
            self.stdout.write(f"Số print areas trong phản hồi: {len(areas)}")
            for area in areas[:20]:
                if not isinstance(area, dict):
                    continue
                self.stdout.write(
                    f"  Print area key: {safe(area.get('key'), 70)} | "
                    f"Tên: {safe(area.get('name'))} | "
                    f"Số size áp dụng: {len(area.get('sizes') or []) if isinstance(area.get('sizes'), list) else 'không rõ'}"
                )
            self.stdout.write(
                "Kiểm tra trực tiếp trên Dreamship trước khi xác nhận mapping; "
                "chưa tạo đơn, chưa gửi file in."
            )
            return

        keyword = options["keyword"].strip().casefold()
        if not keyword or len(keyword) > 80:
            raise CommandError("--keyword không được để trống hoặc dài hơn 80 ký tự.")
        scanned = 0
        matches = []
        seen_page_signatures = set()
        page_size = 50
        self.stdout.write(f"TÌM DREAMSHIP CATALOG – keyword: {safe(keyword)}")
        for page in range(1, max_pages + 1):
            data = get_json("items/", params={"page": page, "limit": page_size})
            rows = unwrap_list(data)
            if rows is None:
                raise CommandError("Dreamship thay đổi định dạng kết quả /items/.")
            if not rows:
                break
            signature = tuple(str(x.get("id")) for x in rows if isinstance(x, dict))
            if signature in seen_page_signatures:
                self.stdout.write(self.style.WARNING(
                    "API lặp lại trang trước; dừng để tránh liệt kê trùng."
                ))
                break
            seen_page_signatures.add(signature)
            scanned += len(rows)
            for item in rows:
                if not isinstance(item, dict):
                    continue
                name = safe(item.get("name") or item.get("title"), 150)
                if keyword in name.casefold():
                    matches.append((item.get("id"), name))
            # Dreamship may cap the response at 50 even if a larger limit is requested.
            # Only stop on a partial page or an explicit API next=null, never compare to 100.
            if isinstance(data, dict) and "next" in data and data.get("next") is None:
                break
            if len(rows) < page_size:
                break

        self.stdout.write(f"Đã kiểm tra {scanned} Catalog Items trong tối đa {max_pages} trang.")
        if matches:
            for ident, name in matches[:30]:
                self.stdout.write(f"  Item ID: {safe(ident)} | {name}")
            if len(matches) > 30:
                self.stdout.write(f"Còn {len(matches)-30} kết quả khác chưa hiển thị.")
            self.stdout.write(
                "Dùng --item-id <ID> để xem item variants và print areas."
            )
        else:
            self.stdout.write(self.style.WARNING(
                "Chưa tìm thấy. Có thể sản phẩm ở trang khác hoặc có tên khác. "
                "Thử --max-pages 10 hoặc --keyword khác."
            ))
        self.stdout.write(
            "CHỈ ĐỌC: không tạo sản phẩm, không tạo đơn, không gửi xưởng hoặc sửa database."
        )
