import json
from getpass import getpass
import sys
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.core.exceptions import ValidationError

from pod.models import Product, ProductCategory, Workshop, WorkshopCapability
from routing.coursework import GROUP_PREFIX, WORKSHOPS
from routing.demo_intake import stage
from routing.models import ProviderProductMapping

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


class Command(BaseCommand):
    help = "Khởi tạo 5 xưởng demo và staging UAT-001; không gọi dịch vụ ngoài."

    def add_arguments(self, parser):
        parser.add_argument("--ready", action="store_true", help="Đồng bộ fixture khi đã có đủ thiết kế.")
        parser.add_argument("--accounts", action="store_true", help="Tạo 5 tài khoản demo với mật khẩu nhập ẩn.")

    def handle(self, *args, **options):
        passwords = {}
        if options["accounts"]:
            if not sys.stdin.isatty():
                raise CommandError("--accounts cần terminal tương tác để nhập mật khẩu an toàn.")
            for letter in "ABCDE":
                username = f"warmistry-uat-{letter.lower()}"
                if get_user_model().objects.filter(username=username).exists():
                    continue
                password = getpass(f"Mật khẩu riêng cho xưởng {letter}: ")
                try:
                    validate_password(password)
                except ValidationError as exc:
                    raise CommandError(" ".join(exc.messages)) from exc
                if password in passwords.values():
                    raise CommandError("Mỗi tài khoản xưởng cần một mật khẩu riêng.")
                passwords[username] = password
        with transaction.atomic():
            self.seed(passwords, options["accounts"])
            name = "coursework_ready.json" if options["ready"] else "coursework_waiting.json"
            stage(json.loads((FIXTURES / name).read_text(encoding="utf-8")), fixture=True)
        self.stdout.write(self.style.SUCCESS("Đã chuẩn bị 5 xưởng và staging UAT-001. Mở /routing/coursework/."))

    def seed(self, passwords, create_accounts):
        workshops = []
        users = get_user_model()
        for index, code in enumerate(WORKSHOPS):
            letter = "ABCDE"[index]
            workshop, _ = Workshop.objects.get_or_create(code=code, defaults={"name": f"Xưởng {letter} · Mô phỏng"})
            workshops.append(workshop)
            if create_accounts:
                group, _ = Group.objects.get_or_create(name=GROUP_PREFIX + code)
                username = f"warmistry-uat-{letter.lower()}"
                user, created = users.objects.get_or_create(username=username)
                if created:
                    user.set_password(passwords[username])
                    user.save(update_fields=["password"])
                    user.groups.add(group)
                elif not user.groups.filter(pk=group.pk).exists():
                    raise CommandError(f"Tài khoản {username} đã tồn tại và có quyền khác.")
        for code, name, variant, indexes in (
            ("TEE", "Áo thun cá nhân hóa", "M", (0, 2)),
            ("MUG", "Cốc cá nhân hóa", "330 ml", (1, 3)),
            ("TOTE", "Túi vải cá nhân hóa", "Standard", (4,)),
        ):
            sku = "UAT-" + code
            category, _ = ProductCategory.objects.get_or_create(code=sku, defaults={"name": name})
            Product.objects.get_or_create(sku=sku, defaults={"name": name, "category": category})
            for index in indexes:
                workshop = workshops[index]
                WorkshopCapability.objects.get_or_create(workshop=workshop, category=category)
                ProviderProductMapping.objects.get_or_create(
                    source_sku=sku, source_variant=variant, provider=workshop,
                    defaults={
                        "catalog_item_id": sku, "variant_id": variant, "print_area_key": "front",
                        "is_default": index == indexes[0], "is_verified": True, "notes": "Demo học phần",
                    },
                )
