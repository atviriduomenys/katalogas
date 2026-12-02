from django.db import migrations, models
from django.db.models import OuterRef, Subquery


def fill_dataset_average_level(apps, schema_editor):
    """Copies `average_level` of each dataset's first `Metadata` row, lowest pk, to the column (D-081)."""
    ContentType = apps.get_model("contenttypes", "ContentType")
    Dataset = apps.get_model("vitrina_datasets", "Dataset")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    content_type = ContentType.objects.filter(app_label="vitrina_datasets", model="dataset").first()
    if content_type is None:
        return
    first_level = (
        Metadata.objects.filter(content_type=content_type, object_id=OuterRef("pk"))
        .order_by("pk")
        .values("average_level")[:1]
    )
    Dataset.objects.update(average_level=Subquery(first_level))


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_datasets", "0050_dataset_schema_file"),
        ("vitrina_structure", "0069_modelscopeelement_eli_backfill"),
    ]

    operations = [
        migrations.AddField(
            model_name="dataset",
            name="average_level",
            field=models.IntegerField(blank=True, null=True),
        ),
        migrations.RunPython(fill_dataset_average_level, migrations.RunPython.noop),
    ]
