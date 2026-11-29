import json
import uuid

from django.conf import settings
from django.db import migrations
from django.db.models import F, Max

# Spec 6.2, 6.8 Phase 3, task 29: one EnumElement per enum list and one EnumItemElement per distinct item content, and a
# root VersionElement per list and per item of each version. Old versions are drafts, so each row's origin is the version.
# The rules of `vitrina/structure/services.py` (`ENUM_NAMESPACE`, `enum_uuid`) are copied here, as in 0035 and 0037.

ENUM_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://data.gov.lt/katalogas/enum")

# The `Metadata` integer codes, as the import reads and the export writes them.
ACCESS = {0: "private", 1: "protected", 2: "public", 3: "open"}
VISIBILITY = {0: "private", 1: "protected", 2: "package", 3: "public"}

# `Metadata.title` and `description` have no language. The import wrote them in the UI language, so this is the language
# of the backfill (an assumption, as in 6.9).
LANGUAGE = settings.LANGUAGE_CODE


def enum_uuid(owner_uuid: str, name: str) -> str:
    return str(uuid.uuid5(ENUM_NAMESPACE, json.dumps([owner_uuid, name])))


def backfill_enums(apps, schema_editor):
    """An enum list is kept when its owner (the dataset, or a property that has a row in the version) has one. A list with
    no item in the version gets no row, as the legacy render writes nothing for it.

    The index of an item is after the highest index of its version, so the header, models and properties keep theirs.
    The items follow in the order of their owner's index (the dataset first), then the legacy enum and item pk, which is
    the order the legacy render writes. The list has no index: it is not a row of the document (spec 6.2).
    """
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    Enum = apps.get_model("vitrina_structure", "Enum")
    EnumItem = apps.get_model("vitrina_structure", "EnumItem")
    EnumElement = apps.get_model("vitrina_structure", "EnumElement")
    EnumItemElement = apps.get_model("vitrina_structure", "EnumItemElement")
    EnumItemElementTranslation = apps.get_model("vitrina_structure", "EnumItemElementTranslation")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    dataset_ct = ContentType.objects.get_or_create(app_label="vitrina_datasets", model="dataset")[0]
    property_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="property")[0]
    item_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="enumitem")[0]
    list_element_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="enumelement")[0]
    item_element_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="enumitemelement")[0]
    property_element_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="propertyelement")[0]

    # The uuid of each dataset and property per version, from their legacy Metadata rows (the first, as the table reads).
    owner_uuid = {}
    owners = (
        Metadata.objects.filter(content_type_id__in=[dataset_ct.pk, property_ct.pk], metadata_version__isnull=False)
        .order_by(F("order").asc(nulls_last=True), "pk")
        .values_list("content_type_id", "object_id", "metadata_version_id", "uuid")
    )
    for content_type_id, object_id, version_id, uuid_ in owners:
        owner_uuid.setdefault((content_type_id, object_id, version_id), uuid_)

    # The rows of the properties of each version, with their index: a property-level list is numbered after its property.
    property_index = {
        (version_id, uuid_): index or 0
        for version_id, uuid_, index in VersionElement.objects.filter(
            element_type_id=property_element_ct.pk, current_id__isnull=False
        ).values_list("version_id", "uuid", "index")
    }

    # The first Metadata row of each item per version, as the legacy render reads it.
    item_meta = {}
    metas = (
        Metadata.objects.filter(content_type_id=item_ct.pk, metadata_version__isnull=False)
        .select_related("status")
        .order_by(F("order").asc(nulls_last=True), "pk")
    )
    for meta in metas:
        item_meta.setdefault((meta.object_id, meta.metadata_version_id), meta)

    items_of = {}
    for item in EnumItem.objects.filter(metadata_version__isnull=False).order_by("pk"):
        items_of.setdefault(item.enum_id, []).append(item)

    lists = []  # (version, owner rank, legacy enum pk, legacy enum, owner uuid, [(item, meta)])
    for enum in Enum.objects.filter(metadata_version__isnull=False).order_by("pk"):
        version_id = enum.metadata_version_id
        if enum.content_type_id == dataset_ct.pk:
            rank, owner = 0, owner_uuid.get((dataset_ct.pk, enum.object_id, version_id))
        elif enum.content_type_id == property_ct.pk:
            owner = owner_uuid.get((property_ct.pk, enum.object_id, version_id))
            rank = property_index.get((version_id, owner))
            if rank is None:
                continue
        else:
            continue
        if owner is None:
            continue
        items = []
        for item in items_of.get(enum.pk, []):
            meta = item_meta.get((item.pk, version_id))
            if item.metadata_version_id == version_id and meta is not None:
                items.append((item, meta))
        if items:
            lists.append((version_id, rank, enum.pk, enum, owner, items))
    lists.sort(key=lambda entry: entry[:3])

    top_index = {
        row["version_id"]: row["top"] or 0
        for row in VersionElement.objects.values("version_id").annotate(top=Max("index"))
    }
    next_index = {}
    list_pk = {}  # list uuid -> EnumElement pk, so identical lists are one variation
    elements = {}  # item content key -> EnumItemElement pk, so identical content is one variation
    seen_lists = set()  # (version, list uuid)
    seen_items = set()  # (version, item uuid): one row per item per version
    for version_id, _rank, _pk, enum, owner, items in lists:
        list_uuid = enum_uuid(owner, enum.name)
        if (version_id, list_uuid) not in seen_lists:
            seen_lists.add((version_id, list_uuid))
            if list_uuid not in list_pk:
                list_pk[list_uuid] = EnumElement.objects.create(uuid=list_uuid, name=enum.name, owner_uuid=owner).pk
            VersionElement.objects.create(
                version_id=version_id,
                element_type=list_element_ct,
                uuid=list_uuid,
                current_id=list_pk[list_uuid],
                previous_id=None,
                kind="MINOR",
                origin_id=version_id,
                index=None,
            )
        for _item, meta in items:
            if (version_id, meta.uuid) in seen_items:
                continue
            seen_items.add((version_id, meta.uuid))
            values = {
                "name": meta.name or "",
                "uri": meta.uri or "",
                "enum_uuid": list_uuid,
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
                element = EnumItemElement.objects.create(uuid=meta.uuid, **values)
                if title or description:
                    EnumItemElementTranslation.objects.create(
                        master=element, language_code=LANGUAGE, title=title, description=description
                    )
                elements[key] = element.pk
            if version_id not in next_index:
                next_index[version_id] = top_index.get(version_id, 0)
            next_index[version_id] += 1
            VersionElement.objects.create(
                version_id=version_id,
                element_type=item_element_ct,
                uuid=meta.uuid,
                current_id=elements[key],
                previous_id=None,
                kind="MINOR",
                origin_id=version_id,
                index=next_index[version_id],
            )


def remove_enums(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    EnumElement = apps.get_model("vitrina_structure", "EnumElement")
    EnumItemElement = apps.get_model("vitrina_structure", "EnumItemElement")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    types = ContentType.objects.filter(
        app_label="vitrina_structure", model__in=["enumelement", "enumitemelement"]
    ).values_list("pk", flat=True)
    VersionElement.objects.filter(element_type_id__in=types).delete()
    EnumItemElement.objects.all().delete()
    EnumElement.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_structure", "0038_enum_element"),
    ]

    operations = [
        migrations.RunPython(backfill_enums, remove_enums),
    ]
