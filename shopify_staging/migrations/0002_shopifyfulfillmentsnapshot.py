from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("shopify_staging", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="ShopifyFulfillmentSnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("financial_status", models.CharField(blank=True, max_length=40)),
                ("fulfillment_status", models.CharField(blank=True, max_length=40)),
                ("fulfillment_count", models.PositiveIntegerField(default=0)),
                ("tracking_count", models.PositiveIntegerField(default=0)),
                ("fulfillment_statuses", models.JSONField(blank=True, default=list)),
                ("fulfillment_order_access", models.CharField(default="UNAVAILABLE", max_length=40)),
                ("fulfillment_orders", models.JSONField(blank=True, default=list)),
                ("checked_at", models.DateTimeField(auto_now=True)),
                ("order", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="fulfillment_snapshot", to="shopify_staging.shopifyorderstaging")),
            ],
            options={
                "verbose_name": "Ảnh trạng thái Fulfillment Shopify",
                "verbose_name_plural": "Trạng thái Fulfillment Shopify đã kiểm tra",
            },
        ),
    ]
