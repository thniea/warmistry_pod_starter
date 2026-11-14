from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0009_printify_order_observation"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="PrintifyPilotSubmission",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("external_id", models.CharField(max_length=80, unique=True)),
                ("shop_id", models.CharField(max_length=12)),
                ("state", models.CharField(default="PREPARED", max_length=30)),
                ("payload_digest", models.CharField(max_length=64)),
                ("route_fingerprint", models.CharField(max_length=64)),
                ("file_sha256", models.CharField(max_length=64)),
                ("shipping_minor", models.PositiveIntegerField()),
                ("cost_ceiling_minor", models.PositiveIntegerField(blank=True, null=True)),
                ("actual_total_minor", models.PositiveIntegerField(blank=True, null=True)),
                ("approved_at", models.DateTimeField(blank=True, null=True)),
                ("provider_order_id", models.CharField(blank=True, max_length=120)),
                ("provider_status", models.CharField(blank=True, max_length=48)),
                ("last_result", models.CharField(blank=True, max_length=60)),
                ("prepared_at", models.DateTimeField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("approved_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="printify_pilot_approvals", to=settings.AUTH_USER_MODEL)),
                ("intent", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="printify_submission", to="routing.pilotdispatchintent")),
            ],
        ),
        migrations.AddConstraint(
            model_name="printifypilotsubmission",
            constraint=models.UniqueConstraint(condition=~models.Q(provider_order_id=""), fields=("shop_id", "provider_order_id"), name="routing_unique_printify_pilot_remote"),
        ),
    ]
