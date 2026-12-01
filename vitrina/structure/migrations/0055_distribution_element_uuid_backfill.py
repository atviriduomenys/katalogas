from django.db import migrations

# Spec 6.2, 6.9, task 35-1-08, D-028: each legacy distribution gets the uuid of its element row, the key the import finds
# it by. The uuid is the one of its `Metadata` row in the distribution's own version. A distribution with no such row
# (the implicit UAPI resource, or one assigned to no version) keeps "".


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

    for pk, metadata_version_id in DatasetDistribution.objects.filter(metadata_version__isnull=False).values_list(
        "pk", "metadata_version_id"
    ):
        if uuid_ := uuids.get((pk, metadata_version_id)):
            DatasetDistribution.objects.filter(pk=pk).update(element_uuid=uuid_)


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0054_element_flags"),
        ("vitrina_resources", "0020_datasetdistribution_element_uuid"),
    ]

    operations = [
        migrations.RunPython(backfill_element_uuid, migrations.RunPython.noop),
    ]
