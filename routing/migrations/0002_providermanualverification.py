from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0001_initial"),
        ("shopify_staging", "0002_shopifyfulfillmentsnapshot"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ProviderManualVerification",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("original_provider", models.CharField(choices=[
                    ("PRINTIFY", "Printify"), ("DREAMSHIP", "Dreamship"), ("PRINTWAY", "Printway")
                ], max_length=20)),
                ("requested_provider", models.CharField(choices=[
                    ("PRINTIFY", "Printify"), ("DREAMSHIP", "Dreamship"), ("PRINTWAY", "Printway")
                ], max_length=20)),
                ("source_state", models.CharField(choices=[
                    ("NOT_SENT", "Chưa gửi nhà in gốc – đã kiểm tra"),
                    ("CANCELLED_CONFIRMED", "Đã xác nhận hủy/dừng tại nhà in gốc"),
                    ("ALREADY_SENT", "Đã gửi nhà in gốc, chưa xác nhận hủy"),
                    ("IN_PRODUCTION", "Đang sản xuất tại nhà in gốc"),
                    ("UNKNOWN", "Chưa xác minh được"),
                ], max_length=30)),
                ("evidence_reference", models.CharField(max_length=250, verbose_name="Ghi chú bằng chứng (không có dữ liệu khách)")),
                ("snapshot_checked_at", models.DateTimeField(blank=True, null=True)),
                ("verified_at", models.DateTimeField(auto_now_add=True)),
                ("line", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="manual_verifications", to="shopify_staging.shopifylinestaging")),
                ("verified_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "ordering": ["-verified_at", "-id"],
                "verbose_name": "Xác minh nhân viên về nhà in gốc",
                "verbose_name_plural": "Nhật ký xác minh nhà in gốc",
            },
        ),
    ]
