from django.conf import settings
from django.db import migrations
from django.db.models import F

# Spec 6.2, 6.8 Phase 3, task 27: one ModelElement per distinct model content, and a root VersionElement per model row of
# each version. Old versions are drafts, so the row is the draft's own (origin = the version). The migration does not
# import app code: the rules of `vitrina/structure/services.py` are copied here.

# The `Metadata` integer codes, as the import reads and the export writes them.
ACCESS = {0: "private", 1: "protected", 2: "public", 3: "open"}
VISIBILITY = {0: "private", 1: "protected", 2: "package", 3: "public"}

# `Metadata.title` and `description` have no language. The import wrote them in the UI language, so this is the language
# of the backfill (an assumption, as in 6.9).
LANGUAGE = settings.LANGUAGE_CODE


def backfill_models(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    ModelElement = apps.get_model("vitrina_structure", "ModelElement")
    ModelElementTranslation = apps.get_model("vitrina_structure", "ModelElementTranslation")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    model_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="model")[0]
    element_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="modelelement")[0]
    header_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="datasetheader")[0]

    elements = {}  # content key -> ModelElement pk, so identical content is one variation
    seen = set()  # (version, uuid): one row per model per version
    next_index = {}  # version -> the next provisional index
    rows = (
        Metadata.objects.filter(content_type_id=model_ct.pk, metadata_version__isnull=False)
        .select_related("status")
        .order_by("metadata_version_id", F("order").asc(nulls_last=True), "pk")
    )
    for meta in rows:
        version_id = meta.metadata_version_id
        if (version_id, meta.uuid) in seen:
            continue
        seen.add((version_id, meta.uuid))
        values = {
            "name": meta.name or "",
            "uri": meta.uri or "",
            "type": meta.type or "",
            "ref": meta.ref or "",
            "source": meta.source or "",
            "prepare": meta.prepare or "",
            "level_given": meta.level_given,
            "status": meta.status.codename if meta.status_id is not None else "",
            "access": ACCESS.get(meta.access, ""),
            "visibility": VISIBILITY.get(meta.visibility, ""),
            "eli": meta.eli or "",
        }
        title = meta.title or ""
        description = meta.description or ""
        key = (meta.uuid, tuple(values.items()), title, description)
        if key not in elements:
            element = ModelElement.objects.create(uuid=meta.uuid, **values)
            if title or description:
                ModelElementTranslation.objects.create(
                    master=element, language_code=LANGUAGE, title=title, description=description
                )
            elements[key] = element.pk
        if version_id not in next_index:
            # Provisional indexes, after the header row and in reader order. The Manifest build replaces them with the
            # document index (spec 6.5), before the implied values are written.
            header = VersionElement.objects.filter(
                version_id=version_id, element_type_id=header_ct.pk, current_id__isnull=False
            ).first()
            next_index[version_id] = (header.index if header is not None and header.index else 0) + 1
        VersionElement.objects.create(
            version_id=version_id,
            element_type=element_ct,
            uuid=meta.uuid,
            current_id=elements[key],
            previous_id=None,
            kind="MINOR",
            origin_id=version_id,
            index=next_index[version_id],
        )
        next_index[version_id] += 1


def remove_models(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    ModelElement = apps.get_model("vitrina_structure", "ModelElement")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    element_type = ContentType.objects.filter(app_label="vitrina_structure", model="modelelement").first()
    if element_type is not None:
        VersionElement.objects.filter(element_type=element_type).delete()
    ModelElement.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_structure", "0034_model_element"),
    ]

    operations = [
        migrations.RunPython(backfill_models, remove_models),
    ]
