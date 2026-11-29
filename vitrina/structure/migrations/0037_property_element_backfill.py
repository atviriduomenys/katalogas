from django.conf import settings
from django.db import migrations
from django.db.models import F, Max

# Spec 6.2, 6.8 Phase 3, task 28: one PropertyElement per distinct property content, and a root VersionElement per given
# property of each version. Old versions are drafts, so the row is the draft's own (origin = the version). The rules of
# `vitrina/structure/services.py` are copied here, as in 0035.

# The `Metadata` integer codes, as the import reads and the export writes them.
ACCESS = {0: "private", 1: "protected", 2: "public", 3: "open"}
VISIBILITY = {0: "private", 1: "protected", 2: "package", 3: "public"}

# `Metadata.title` and `description` have no language. The import wrote them in the UI language, so this is the language
# of the backfill (an assumption, as in 6.9).
LANGUAGE = settings.LANGUAGE_CODE


def backfill_properties(apps, schema_editor):
    """Only the given properties are rendered (spec 6.5). A nested property's parent (`contact` of `contact.name`) is a
    property that is not given, and gets no row.

    `required` and `unique` come from the `type` cell (`string required`), as booleans: the reader gives False when the
    word is absent (`_parse_dtype_string`). A null in `Metadata`, from a row written before the flags were set, is False.

    A property whose model has no row in its version gets no row: the legacy render never reads it either.

    The index of a property is after the highest index of the version, so the models keep theirs. The properties follow
    in the order of their model's index, then `Metadata.order`, as the import numbers them (spec 6.5, 6.9).
    """
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    Property = apps.get_model("vitrina_structure", "Property")
    PropertyElement = apps.get_model("vitrina_structure", "PropertyElement")
    PropertyElementTranslation = apps.get_model("vitrina_structure", "PropertyElementTranslation")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    model_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="model")[0]
    property_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="property")[0]
    element_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="propertyelement")[0]
    model_element_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="modelelement")[0]

    # The model of each given property (by the Property pk), and the uuid of each model per version.
    given_model = dict(Property.objects.filter(given=True).values_list("pk", "model_id"))
    model_uuid = {
        (object_id, version_id): uuid
        for object_id, version_id, uuid in Metadata.objects.filter(
            content_type_id=model_ct.pk, metadata_version__isnull=False
        ).values_list("object_id", "metadata_version_id", "uuid")
    }
    # The index of each model row, and the highest index of each version, as 0035 and the header left them.
    model_index: dict[tuple[int, str], int] = {}
    for version_id, uuid, index in VersionElement.objects.filter(
        element_type_id=model_element_ct.pk, current_id__isnull=False
    ).values_list("version_id", "uuid", "index"):
        model_index[(version_id, uuid)] = index or 0
    top_index = {
        row["version_id"]: row["top"] or 0
        for row in VersionElement.objects.values("version_id").annotate(top=Max("index"))
    }

    pending: dict[int, list] = {}
    rows = (
        Metadata.objects.filter(content_type_id=property_ct.pk, metadata_version__isnull=False)
        .select_related("status")
        .order_by("metadata_version_id", F("order").asc(nulls_last=True), "pk")
    )
    for meta in rows:
        if meta.object_id not in given_model:
            continue
        version_id = meta.metadata_version_id
        parent = model_uuid.get((given_model[meta.object_id], version_id))
        if parent is None:
            continue
        pending.setdefault(version_id, []).append((meta, parent))

    elements = {}  # content key -> PropertyElement pk, so identical content is one variation
    for version_id, items in pending.items():
        items.sort(
            key=lambda item: (
                model_index.get((version_id, item[1]), 10**9),
                item[0].order is None,
                item[0].order or 0,
                item[0].pk,
            )
        )
        index = top_index.get(version_id, 0)
        seen = set()  # one row per property per version
        for meta, parent in items:
            if meta.uuid in seen:
                continue
            seen.add(meta.uuid)
            values = {
                "name": meta.name or "",
                "uri": meta.uri or "",
                "model_uuid": parent,
                "type": meta.type or "",
                "type_args": meta.type_args or "",
                "required": bool(meta.required),
                "unique": bool(meta.unique),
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
                element = PropertyElement.objects.create(uuid=meta.uuid, **values)
                if title or description:
                    PropertyElementTranslation.objects.create(
                        master=element, language_code=LANGUAGE, title=title, description=description
                    )
                elements[key] = element.pk
            index += 1
            VersionElement.objects.create(
                version_id=version_id,
                element_type=element_ct,
                uuid=meta.uuid,
                current_id=elements[key],
                previous_id=None,
                kind="MINOR",
                origin_id=version_id,
                index=index,
            )


def remove_properties(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    PropertyElement = apps.get_model("vitrina_structure", "PropertyElement")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    element_type = ContentType.objects.filter(app_label="vitrina_structure", model="propertyelement").first()
    if element_type is not None:
        VersionElement.objects.filter(element_type=element_type).delete()
    PropertyElement.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_structure", "0036_property_element"),
    ]

    operations = [
        migrations.RunPython(backfill_properties, remove_properties),
    ]
