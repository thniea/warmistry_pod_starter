from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0002_providermanualverification"),
        ("shopify_staging", "0003_shopify_line_variant"),
    ]

    operations = [
        migrations.AlterField(
            model_name="providerproductmapping",
            name="source_variant",
            field=models.CharField(
                blank=True, max_length=255, verbose_name="Biến thể nguồn"
            ),
        ),
    ]
