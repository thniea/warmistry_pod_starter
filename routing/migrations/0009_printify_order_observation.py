from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0008_teeinblue_artwork_snapshot"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="PrintifyOrderObservation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("shop_id", models.CharField(max_length=12)),
                ("provider_order_id", models.CharField(max_length=120)),
                ("matched_reference", models.CharField(max_length=120)),
                ("provider_status", models.CharField(max_length=48)),
                ("item_count", models.PositiveIntegerField(default=0)),
                ("shipment_count", models.PositiveIntegerField(default=0)),
                ("tracking_count", models.PositiveIntegerField(default=0)),
                ("shipments", models.JSONField(blank=True, default=list)),
                ("checked_at", models.DateTimeField(auto_now=True)),
                ("checked_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("order", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="printify_observations", to="shopify_staging.shopifyorderstaging")),
            ],
            options={"ordering": ["-checked_at", "-pk"]},
        ),
        migrations.AddConstraint(
            model_name="printifyorderobservation",
            constraint=models.UniqueConstraint(fields=("shop_id", "provider_order_id"), name="routing_unique_printify_order_observation"),
        ),
    ]
