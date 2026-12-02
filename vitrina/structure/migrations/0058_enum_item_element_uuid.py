from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0057_model_property_element_uuid_backfill"),
    ]

    operations = [
        migrations.AddField(
            model_name="enumitem",
            name="element_uuid",
            field=models.CharField(blank=True, db_index=True, default="", max_length=255, verbose_name="Elemento id"),
        ),
    ]
