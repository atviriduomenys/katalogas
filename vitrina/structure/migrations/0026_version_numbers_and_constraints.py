from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0025_version_draft_backfill"),
    ]

    operations = [
        migrations.AlterField(
            model_name="version",
            name="major",
            field=models.IntegerField(default=0, verbose_name="Pagrindinis versijos numeris"),
        ),
        migrations.AlterField(
            model_name="version",
            name="minor",
            field=models.IntegerField(default=0, verbose_name="Papildomas versijos numeris"),
        ),
        migrations.AlterField(
            model_name="version",
            name="patch",
            field=models.IntegerField(default=0, verbose_name="Pataisos versijos numeris"),
        ),
        migrations.AlterField(
            model_name="version",
            name="released",
            field=models.DateTimeField(blank=True, null=True, verbose_name="Išleidimo data"),
        ),
        migrations.AddConstraint(
            model_name="version",
            constraint=models.UniqueConstraint(
                condition=models.Q(("draft", False)),
                fields=("dataset", "major", "minor", "patch"),
                name="version_unique_released_number",
            ),
        ),
        migrations.AddConstraint(
            model_name="version",
            constraint=models.UniqueConstraint(
                condition=models.Q(("draft", True), ("parent__isnull", False)),
                fields=("parent",),
                name="version_one_open_draft_per_parent",
            ),
        ),
        migrations.AddConstraint(
            model_name="version",
            constraint=models.UniqueConstraint(
                condition=models.Q(("discontinued__isnull", True), ("draft", True), ("parent__isnull", True)),
                fields=("dataset",),
                name="version_one_root_draft",
            ),
        ),
    ]
