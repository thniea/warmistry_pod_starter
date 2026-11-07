# Generated for Routing MVP; intentionally isolated from existing POD tables.
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("pod", "0002_customerorder_currency_code"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ProviderProductMapping",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("source_sku", models.CharField(max_length=150, verbose_name="SKU Teeinblue / SKU gốc")),
                ("source_variant", models.CharField(blank=True, max_length=100, verbose_name="Biến thể nguồn")),
                ("catalog_item_id", models.CharField(max_length=120, verbose_name="Mã item tại nhà in")),
                ("variant_id", models.CharField(max_length=120, verbose_name="Mã biến thể tại nhà in")),
                ("print_area_key", models.CharField(max_length=100, verbose_name="Vùng in tại nhà in")),
                ("is_default", models.BooleanField(default=False, verbose_name="Nhà in mặc định từ Product Base (đã đối chiếu)")),
                ("is_verified", models.BooleanField(default=False, verbose_name="Đã xác minh tương thích")),
                ("is_active", models.BooleanField(default=True, verbose_name="Đang sử dụng")),
                ("notes", models.TextField(blank=True, verbose_name="Ghi chú kỹ thuật, không chứa dữ liệu khách")),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("provider", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="product_mappings", to="pod.workshop")),
            ],
            options={"verbose_name": "Ánh xạ sản phẩm - nhà in", "verbose_name_plural": "Ánh xạ sản phẩm - nhà in", "ordering": ["source_sku", "provider__name"]},
        ),
        migrations.CreateModel(
            name="ProviderRoute",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("status", models.CharField(choices=[("DRAFT", "Chưa gửi"), ("SIMULATED", "Đã gửi mô phỏng"), ("SENT", "Đã gửi thật qua API"), ("BLOCKED", "Bị chặn / chờ xác minh")], default="DRAFT", max_length=16)),
                ("decided_at", models.DateTimeField(blank=True, null=True)),
                ("sent_at", models.DateTimeField(blank=True, null=True)),
                ("external_order_id", models.CharField(blank=True, max_length=120)),
                ("reason", models.CharField(blank=True, max_length=300)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("decided_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("item", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="provider_route", to="pod.orderitem")),
                ("mapping", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="routes", to="routing.providerproductmapping")),
                ("original_provider", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="original_routes", to="pod.workshop", verbose_name="Nhà in mặc định của Product Base")),
                ("selected_provider", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="selected_routes", to="pod.workshop", verbose_name="Nhà in được chọn cho đơn")),
            ],
            options={"verbose_name": "Tuyến nhà in theo dòng hàng", "verbose_name_plural": "Tuyến nhà in theo dòng hàng"},
        ),
        migrations.CreateModel(
            name="ProviderDispatchAttempt",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("idempotency_key", models.CharField(max_length=120, unique=True)),
                ("mode", models.CharField(default="SIMULATION", max_length=24)),
                ("result", models.CharField(default="SIMULATED", max_length=24)),
                ("external_reference", models.CharField(blank=True, max_length=120)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("fulfillment", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="dispatch_attempts", to="pod.fulfillmentorder")),
                ("order", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="provider_attempts", to="pod.customerorder")),
                ("provider", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="dispatch_attempts", to="pod.workshop")),
            ],
            options={"verbose_name": "Lượt gửi nhà in", "verbose_name_plural": "Lượt gửi nhà in"},
        ),
        migrations.CreateModel(
            name="ProviderRouteEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("event_type", models.CharField(max_length=60)),
                ("description", models.CharField(blank=True, max_length=300)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("route", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="events", to="routing.providerroute")),
            ],
            options={"verbose_name": "Nhật ký điều phối", "verbose_name_plural": "Nhật ký điều phối", "ordering": ["-created_at"]},
        ),
        migrations.AddConstraint(
            model_name="providerproductmapping",
            constraint=models.UniqueConstraint(fields=("source_sku", "source_variant", "provider"), name="routing_unique_sku_variant_provider"),
        ),
    ]
