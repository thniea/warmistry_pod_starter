from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0005_teeinblue_source_and_routing_draft"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PilotDispatchIntent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("route_fingerprint", models.CharField(max_length=64)),
                ("slot_number", models.PositiveSmallIntegerField(choices=[(1, "Pilot 1"), (2, "Pilot 2")], help_text="Hai slot lifetime; không tái sử dụng sau khi thu hồi.", unique=True)),
                ("provider", models.CharField(choices=[("PRINTIFY", "Printify"), ("DREAMSHIP", "Dreamship"), ("PRINTWAY", "Printway")], max_length=20)),
                ("mode", models.CharField(choices=[("ORIGINAL", "Giữ nhà in Teeinblue"), ("OVERRIDE", "Đổi nhà in")], max_length=12)),
                ("status", models.CharField(choices=[("REQUESTED", "Nhân viên yêu cầu kiểm tra pilot"), ("REVIEWED_OFFLINE", "Chủ sở hữu đã rà soát nội bộ (chưa được gửi)"), ("REVOKED", "Thu hồi yêu cầu pilot")], default="REQUESTED", max_length=20)),
                ("reference", models.CharField(max_length=80, unique=True)),
                ("rationale", models.CharField(max_length=200)),
                ("reviewed_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("line", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="pilot_intent", to="shopify_staging.shopifylinestaging")),
                ("requested_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="pilot_intents_requested", to=settings.AUTH_USER_MODEL)),
                ("reviewed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="pilot_intents_reviewed", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="PilotDispatchReservation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("idempotency_key", models.CharField(max_length=80, unique=True)),
                ("request_fingerprint", models.CharField(max_length=64)),
                ("status", models.CharField(default="RESERVED_NO_NETWORK", max_length=32)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("intent", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="reservation", to="routing.pilotdispatchintent")),
                ("line", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="pilot_reservation", to="shopify_staging.shopifylinestaging")),
            ],
        ),
        migrations.CreateModel(
            name="PilotDispatchEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("event_type", models.CharField(max_length=40)),
                ("description", models.CharField(max_length=220)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("actor", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("intent", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="events", to="routing.pilotdispatchintent")),
            ],
            options={"ordering": ["-created_at", "-pk"]},
        ),
    ]
