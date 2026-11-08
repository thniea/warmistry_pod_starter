from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0003_mapping_variant_length"),
    ]

    operations = [
        migrations.AddField(
            model_name="providerproductmapping",
            name="print_provider_id",
            field=models.CharField(
                blank=True,
                default="",
                help_text=(
                    "Chỉ dùng với PRINTIFY. Blueprint ID và Variant ID "
                    "không xác định nhà in con."
                ),
                max_length=32,
                verbose_name="Printify Print Provider ID (VD 39 = SwiftPOD)",
            ),
        ),
    ]
