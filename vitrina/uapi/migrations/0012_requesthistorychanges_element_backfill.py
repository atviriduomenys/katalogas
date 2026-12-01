from django.db import migrations


def link_version_elements(apps, schema_editor):
    """Each row gets the VersionElement of its Metadata's (metadata_version, uuid). A row with no match stays null."""
    RequestHistoryChanges = apps.get_model("vitrina_uapi", "RequestHistoryChanges")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    rows = list(
        RequestHistoryChanges.objects.filter(element__isnull=False).values_list(
            "pk", "element__metadata_version", "element__uuid"
        )
    )
    found = {}
    for change_pk, version_id, uuid in rows:
        if version_id is None:
            continue
        if (version_id, uuid) not in found:
            found[(version_id, uuid)] = (
                VersionElement.objects.filter(version_id=version_id, uuid=uuid).values_list("pk", flat=True).first()
            )
        if found[(version_id, uuid)] is not None:
            RequestHistoryChanges.objects.filter(pk=change_pk).update(version_element_id=found[(version_id, uuid)])


def restore_metadata_links(apps, schema_editor):
    """Reverse: the Metadata of a row's VersionElement, when the row has one. Other rows stay null."""
    RequestHistoryChanges = apps.get_model("vitrina_uapi", "RequestHistoryChanges")
    Metadata = apps.get_model("vitrina_structure", "Metadata")

    rows = list(
        RequestHistoryChanges.objects.filter(version_element__isnull=False).values_list(
            "pk", "version_element__version", "version_element__uuid"
        )
    )
    for change_pk, version_id, uuid in rows:
        metadata_pk = (
            Metadata.objects.filter(metadata_version_id=version_id, uuid=uuid)
            .order_by("pk")
            .values_list("pk", flat=True)
            .first()
        )
        if metadata_pk is not None:
            RequestHistoryChanges.objects.filter(pk=change_pk).update(element_id=metadata_pk)


class Migration(migrations.Migration):
    """Step 2 of 3. Its own migration, so the updates do not share a transaction with the ALTER in step 3 (pending triggers)."""

    dependencies = [
        ("vitrina_uapi", "0011_requesthistorychanges_version_element"),
    ]

    operations = [
        migrations.RunPython(link_version_elements, restore_metadata_links),
    ]
