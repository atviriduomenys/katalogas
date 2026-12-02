from django.db import migrations

# Spec 6.9, task 35-1-17 unit 05, D-076: each legacy scope gets the uuid of its `Metadata` row in the same version, the key
# the import finds it by. A scope with no such `Metadata` row keeps "".


def backfill_element_uuid(apps, schema_editor=None):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    ModelScope = apps.get_model("vitrina_structure", "ModelScope")

    content_type = ContentType.objects.get_or_create(app_label="vitrina_structure", model="modelscope")[0]
    # The first `Metadata` row of each (object, version) pair, by pk.
    uuids: dict[tuple[int, int], str] = {}
    for object_id, metadata_version_id, uuid_ in (
        Metadata.objects.filter(content_type_id=content_type.pk, metadata_version__isnull=False)
        .order_by("pk")
        .values_list("object_id", "metadata_version_id", "uuid")
    ):
        uuids.setdefault((object_id, metadata_version_id), uuid_)

    for pk, metadata_version_id in ModelScope.objects.filter(metadata_version__isnull=False).values_list(
        "pk", "metadata_version_id"
    ):
        if uuid_ := uuids.get((pk, metadata_version_id)):
            ModelScope.objects.filter(pk=pk).update(element_uuid=uuid_)


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0066_modelscope_element_uuid"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(backfill_element_uuid, migrations.RunPython.noop),
    ]
