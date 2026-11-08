from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("shopify_staging", "0002_shopifyfulfillmentsnapshot")]

    operations = [
        migrations.AddField(
            model_name="shopifylinestaging",
            name="variant_title",
            field=models.CharField(
                blank=True, max_length=255,
                verbose_name="Biến thể Shopify tại thời điểm đặt"
            ),
        ),
        migrations.AddField(
            model_name="shopifylinestaging",
            name="shopify_sku",
            field=models.CharField(
                blank=True, max_length=150,
                verbose_name="SKU Shopify"
            ),
        ),
    ]
