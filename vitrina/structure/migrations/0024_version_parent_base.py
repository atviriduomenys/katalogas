import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0023_version_draft_discontinued"),
    ]

    operations = [
        migrations.AddField(
            model_name="version",
            name="parent",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.RESTRICT,
                related_name="children",
                to="vitrina_structure.version",
                verbose_name="Tėvinė versija",
            ),
        ),
        migrations.AddField(
            model_name="version",
            name="base",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="based_versions",
                to="vitrina_structure.version",
                verbose_name="Bazinė versija",
            ),
        ),
    ]
