from django.db import migrations

# Spec 6.9, task 35-1-12, D-083: the resource page's identity is `DatasetDistribution.element_uuid`, so each resource with
# an empty key gets the uuid of its `Metadata` row in its own version (the lowest pk). A resource with no such row keeps "".


def backfill_element_uuid(apps, schema_editor=None):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    DatasetDistribution = apps.get_model("vitrina_resources", "DatasetDistribution")

    distribution_ct = ContentType.objects.get_or_create(app_label="vitrina_resources", model="datasetdistribution")[0]

    # The first `Metadata` row of each (distribution, version) pair, by pk.
    uuids: dict[tuple[int, int], str] = {}
    for object_id, metadata_version_id, uuid_ in (
        Metadata.objects.filter(content_type_id=distribution_ct.pk, metadata_version__isnull=False)
        .order_by("pk")
        .values_list("object_id", "metadata_version_id", "uuid")
    ):
        uuids.setdefault((object_id, metadata_version_id), uuid_)

    for pk, metadata_version_id in DatasetDistribution.objects.filter(element_uuid="").values_list(
        "pk", "metadata_version_id"
    ):
        if uuid_ := uuids.get((pk, metadata_version_id)):
            DatasetDistribution.objects.filter(pk=pk).update(element_uuid=uuid_)


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_resources", "0021_datasetdistribution_schema_file"),
        ("vitrina_structure", "0069_modelscopeelement_eli_backfill"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(backfill_element_uuid, migrations.RunPython.noop),
    ]
