import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Spec 6.8 Phase 3, 6.9 (35-1 item b). Step 1 of 3: the new nullable link, and the old one made nullable."""

    dependencies = [
        ("vitrina_uapi", "0010_alter_agentenvironment_uri"),
        ("vitrina_structure", "0055_distribution_element_uuid_backfill"),
    ]

    operations = [
        migrations.AlterField(
            model_name="requesthistorychanges",
            name="element",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                to="vitrina_structure.metadata",
                verbose_name="Elementas",
            ),
        ),
        migrations.AddField(
            model_name="requesthistorychanges",
            name="version_element",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                to="vitrina_structure.versionelement",
                verbose_name="Elementas",
            ),
        ),
    ]
