from django.db import migrations

# Spec 6.9, task 35-1-16, D-065: each legacy model and property gets the uuid of its `Metadata` row in the same version,
# the key the import and the UI find it by. A row with no such `Metadata` row keeps "".


def backfill_element_uuid(apps, schema_editor=None):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    Model = apps.get_model("vitrina_structure", "Model")
    Property = apps.get_model("vitrina_structure", "Property")

    for model_cls in (Model, Property):
        content_type = ContentType.objects.get_or_create(
            app_label="vitrina_structure", model=model_cls._meta.model_name
        )[0]
        # The first `Metadata` row of each (object, version) pair, by pk.
        uuids: dict[tuple[int, int], str] = {}
        for object_id, metadata_version_id, uuid_ in (
            Metadata.objects.filter(content_type_id=content_type.pk, metadata_version__isnull=False)
            .order_by("pk")
            .values_list("object_id", "metadata_version_id", "uuid")
        ):
            uuids.setdefault((object_id, metadata_version_id), uuid_)

        for pk, metadata_version_id in model_cls.objects.filter(metadata_version__isnull=False).values_list(
            "pk", "metadata_version_id"
        ):
            if uuid_ := uuids.get((pk, metadata_version_id)):
                model_cls.objects.filter(pk=pk).update(element_uuid=uuid_)


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0056_model_property_element_uuid"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(backfill_element_uuid, migrations.RunPython.noop),
    ]
