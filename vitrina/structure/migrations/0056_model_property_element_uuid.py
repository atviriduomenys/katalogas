from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0055_distribution_element_uuid_backfill"),
    ]

    operations = [
        migrations.AddField(
            model_name="model",
            name="element_uuid",
            field=models.CharField(blank=True, db_index=True, default="", max_length=255, verbose_name="Elemento id"),
        ),
        migrations.AddField(
            model_name="property",
            name="element_uuid",
            field=models.CharField(blank=True, db_index=True, default="", max_length=255, verbose_name="Elemento id"),
        ),
    ]
