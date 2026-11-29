from django.db import migrations
from django.db.models import F

# Spec 6.2, 6.9, task 26: one DatasetHeader row per distinct header content, and a root VersionElement per version that
# has a dataset Metadata row. Old versions are drafts, so the header is the draft's own (origin = the version). The
# migration does not import app code: the manifest rules are copied here.

# The `Metadata` integer codes, as `vitrina/structure/manifest.py` writes them.
ACCESS = {0: "private", 1: "protected", 2: "public", 3: "open"}
VISIBILITY = {0: "private", 1: "protected", 2: "package", 3: "public"}


def _first(rows, version_id):
    return rows.filter(metadata_version_id=version_id).order_by(F("order").asc(nulls_last=True), "pk").first()


def _index(apps, version, structure_id, ids):
    """One more than the structure prefixes the manifest writes: a named prefix of the current structure (6.9)."""
    if structure_id is None:
        return 1
    Prefix = apps.get_model("vitrina_structure", "Prefix")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    count = 0
    for prefix in Prefix.objects.filter(
        content_type_id=ids["structure"], object_id=structure_id, metadata_version_id=version.pk
    ):
        meta = _first(Metadata.objects.filter(content_type_id=ids["prefix"], object_id=prefix.pk), version.pk)
        if meta is not None and (meta.name or "").strip():
            count += 1
    return count + 1


def backfill_headers(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Dataset = apps.get_model("vitrina_datasets", "Dataset")
    DatasetTranslation = apps.get_model("vitrina_datasets", "DatasetTranslation")
    Version = apps.get_model("vitrina_structure", "Version")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    DatasetHeader = apps.get_model("vitrina_structure", "DatasetHeader")
    DatasetHeaderTranslation = apps.get_model("vitrina_structure", "DatasetHeaderTranslation")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    ids = {
        "dataset": ContentType.objects.get_or_create(app_label="vitrina_datasets", model="dataset")[0].pk,
        "structure": ContentType.objects.get_or_create(app_label="vitrina_datasets", model="datasetstructure")[0].pk,
        "prefix": ContentType.objects.get_or_create(app_label="vitrina_structure", model="prefix")[0].pk,
    }
    header_type = ContentType.objects.get_or_create(app_label="vitrina_structure", model="datasetheader")[0]
    structure_of = dict(Dataset.objects.values_list("pk", "current_structure_id"))

    headers = {}  # content key -> DatasetHeader pk, so an identical header is one row
    for version in Version.objects.order_by("pk"):
        meta = _first(
            Metadata.objects.filter(content_type_id=ids["dataset"], object_id=version.dataset_id).select_related(
                "status"
            ),
            version.pk,
        )
        if meta is None:
            continue
        texts = list(DatasetTranslation.objects.filter(master_id=version.dataset_id))
        title = {t.language_code: t.title for t in texts if t.title}
        description = {t.language_code: t.description for t in texts if t.description}
        values = {
            "name": meta.name or "",
            "uri": meta.uri or "",
            "type": meta.type or "",
            # An empty status cell gets the default status (`_get_status`), so the default is "not given" here.
            "status": "" if meta.status_id is None or meta.status.is_default else meta.status.codename,
            "access": ACCESS.get(meta.access, ""),
            "visibility": VISIBILITY.get(meta.visibility, ""),
            "eli": meta.eli or "",
            "level": meta.level_given,
        }
        key = (meta.uuid, tuple(values.items()), tuple(sorted(title.items())), tuple(sorted(description.items())))
        if key not in headers:
            header = DatasetHeader.objects.create(uuid=meta.uuid, **values)
            for language in sorted(set(title) | set(description)):
                DatasetHeaderTranslation.objects.create(
                    master=header,
                    language_code=language,
                    title=title.get(language, ""),
                    description=description.get(language, ""),
                )
            headers[key] = header.pk
        VersionElement.objects.create(
            version=version,
            element_type=header_type,
            uuid=meta.uuid,
            current_id=headers[key],
            previous_id=None,
            kind="MINOR",
            origin=version,
            index=_index(apps, version, structure_of.get(version.dataset_id), ids),
        )


def remove_headers(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    DatasetHeader = apps.get_model("vitrina_structure", "DatasetHeader")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    header_type = ContentType.objects.filter(app_label="vitrina_structure", model="datasetheader").first()
    if header_type is not None:
        VersionElement.objects.filter(element_type=header_type).delete()
    DatasetHeader.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_datasets", "0048_dataset_relation_pins"),
        ("vitrina_structure", "0032_dataset_header_translations"),
    ]

    operations = [
        migrations.RunPython(backfill_headers, remove_headers),
    ]
