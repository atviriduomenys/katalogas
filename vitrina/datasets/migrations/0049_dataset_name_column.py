from django.db import migrations, models
from django.db.models import OuterRef, Subquery, Value
from django.db.models.functions import Coalesce


def fill_dataset_name(apps, schema_editor):
    """Copies the name of each dataset's first `Metadata` row, lowest pk, to the column (D-064)."""
    ContentType = apps.get_model("contenttypes", "ContentType")
    Dataset = apps.get_model("vitrina_datasets", "Dataset")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    content_type = ContentType.objects.filter(app_label="vitrina_datasets", model="dataset").first()
    if content_type is None:
        return
    first_name = (
        Metadata.objects.filter(content_type=content_type, object_id=OuterRef("pk")).order_by("pk").values("name")[:1]
    )
    Dataset.objects.update(name=Coalesce(Subquery(first_name), Value("")))


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_datasets", "0048_dataset_relation_pins"),
        ("vitrina_structure", "0055_distribution_element_uuid_backfill"),
    ]

    operations = [
        migrations.AddField(
            model_name="dataset",
            name="name",
            field=models.CharField(blank=True, default="", max_length=400),
        ),
        migrations.RunPython(fill_dataset_name, migrations.RunPython.noop),
    ]
