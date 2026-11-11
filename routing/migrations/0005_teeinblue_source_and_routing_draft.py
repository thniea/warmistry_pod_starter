# Teeinblue Product Base assignment and independent Shopify routing draft.
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0004_printify_print_provider_id"),
        ("shopify_staging", "0003_shopify_line_variant"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="TeeinblueProviderAssignment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("assigned_provider", models.CharField(choices=[("PRINTIFY","Printify"),("DREAMSHIP","Dreamship"),("PRINTWAY","Printway")], max_length=20)),
                ("source_method", models.CharField(choices=[
                    ("STAFF_PRODUCT_BASE","Nhân viên đối chiếu Product Base trên Teeinblue"),
                    ("TEEINBLUE_API","Đọc trực tiếp API Teeinblue đã xác minh"),
                ], max_length=32)),
                ("source_reference", models.CharField(max_length=120, help_text="Product Base ID hoặc mã tham chiếu nội bộ; không ghi thông tin khách.")),
                ("version", models.PositiveIntegerField(default=1)),
                ("observed_at", models.DateTimeField(auto_now=True)),
                ("line", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="teeinblue_assignment", to="shopify_staging.shopifylinestaging")),
                ("recorded_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="StagingRoutingPlan",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("original_provider", models.CharField(choices=[("PRINTIFY","Printify"),("DREAMSHIP","Dreamship"),("PRINTWAY","Printway")], max_length=20)),
                ("selected_provider", models.CharField(choices=[("PRINTIFY","Printify"),("DREAMSHIP","Dreamship"),("PRINTWAY","Printway")], max_length=20)),
                ("routing_mode", models.CharField(choices=[("ORIGINAL","Giữ nhà in Teeinblue"),("OVERRIDE","Đổi nhà in")], max_length=12)),
                ("assignment_version", models.PositiveIntegerField()),
                ("status", models.CharField(choices=[("DRAFT","Lựa chọn nháp – chưa gửi"),("STALE","Đã thay đổi thông tin nguồn – cần chọn lại")], default="DRAFT", max_length=12)),
                ("reason", models.CharField(blank=True, max_length=250)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("line", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="routing_plan", to="shopify_staging.shopifylinestaging")),
                ("mapping", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="staging_routing_plans", to="routing.providerproductmapping")),
                ("selected_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="StagingRoutingEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("event_type", models.CharField(max_length=40)),
                ("original_provider", models.CharField(blank=True, max_length=20)),
                ("selected_provider", models.CharField(blank=True, max_length=20)),
                ("description", models.CharField(blank=True, max_length=250)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("actor", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("line", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="staging_routing_events", to="shopify_staging.shopifylinestaging")),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
    ]
