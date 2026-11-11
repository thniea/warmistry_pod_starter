from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0006_pilot_dispatch_foundation"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="TeeinblueOrderReconciliation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("teeinblue_order_id", models.CharField(max_length=80, unique=True)),
                ("platform_order_id", models.CharField(max_length=120)),
                ("teeinblue_order_name", models.CharField(blank=True, max_length=80)),
                ("shop_domain", models.CharField(blank=True, max_length=180)),
                ("financial_status", models.CharField(blank=True, max_length=40)),
                ("fulfillment_status", models.CharField(blank=True, max_length=40)),
                ("teeinblue_status", models.CharField(blank=True, max_length=40)),
                ("item_count", models.PositiveIntegerField(blank=True, null=True)),
                ("known_order_fields", models.JSONField(blank=True, default=list)),
                ("known_item_fields", models.JSONField(blank=True, default=list)),
                ("design_structure_present", models.BooleanField(default=False)),
                ("provider_assignment_verified", models.BooleanField(default=False)),
                ("evidence_fingerprint", models.CharField(max_length=64)),
                ("checked_at", models.DateTimeField(auto_now=True)),
                ("checked_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("order", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="teeinblue_reconciliation", to="shopify_staging.shopifyorderstaging")),
            ],
        ),
        migrations.CreateModel(
            name="TeeinblueReconciliationEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("event_type", models.CharField(max_length=30)),
                ("previous_fingerprint", models.CharField(blank=True, max_length=64)),
                ("current_fingerprint", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("actor", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("evidence", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="events", to="routing.teeinblueorderreconciliation")),
            ],
            options={"ordering": ["-created_at", "-pk"]},
        ),
    ]
