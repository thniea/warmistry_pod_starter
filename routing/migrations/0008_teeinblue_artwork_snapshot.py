from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0007_teeinblue_order_reconciliation"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="TeeinblueArtworkSnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("teeinblue_order_id", models.CharField(max_length=80)),
                ("source_fingerprint", models.CharField(max_length=64)),
                ("local_fingerprint", models.CharField(max_length=64)),
                ("rows", models.JSONField(default=list)),
                ("unmatched_remote_count", models.PositiveIntegerField(default=0)),
                ("remote_count", models.PositiveIntegerField(default=0)),
                ("checked_at", models.DateTimeField(auto_now=True)),
                ("checked_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("order", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="teeinblue_artwork_snapshot", to="shopify_staging.shopifyorderstaging")),
            ],
        ),
    ]
