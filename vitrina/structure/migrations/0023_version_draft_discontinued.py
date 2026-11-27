from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0022_manifest_state_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="version",
            name="draft",
            field=models.BooleanField(default=False, verbose_name="Juodraštis"),
        ),
        migrations.AddField(
            model_name="version",
            name="discontinued",
            field=models.DateField(blank=True, null=True, verbose_name="Palaikymo pabaigos data"),
        ),
        migrations.AlterField(
            model_name="base",
            name="metadata_version",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="bases",
                to="vitrina_structure.version",
                verbose_name="Versija",
            ),
        ),
    ]
