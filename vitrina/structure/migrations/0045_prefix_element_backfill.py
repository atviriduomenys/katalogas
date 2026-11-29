from django.conf import settings
from django.db import migrations
from django.db.models import F, Max

# Spec 6.2, 6.8 Phase 3, task 32: one PrefixElement per distinct prefix content, and a root VersionElement per prefix of
# each version. Old versions are drafts, so each row's origin is the version. The rules of
# `vitrina/structure/services.py` (`_load_prefix_element`) are copied here, as in 0035, 0037, 0039, 0041 and 0043.

# `Metadata.title` and `description` have no language. The import wrote them in the UI language, so this is the language
# of the backfill (an assumption, as in 6.9).
LANGUAGE = settings.LANGUAGE_CODE

# The structure's own prefixes are read before the header, the dataset's after it (spec 6.5). The owner of a structure
# prefix is "" (the manifest), and the owner of a dataset prefix is the uuid of the dataset's header row.
STRUCTURE_RANK = 0
DATASET_RANK = 1


def backfill_prefixes(apps, schema_editor):
    """A prefix is kept for each prefix row of a version, with the header row of its dataset in the version.

    The index of a prefix is after the highest index of its version, so the header and the models keep theirs. The
    prefixes follow in the order the render reads them: the structure's, then the dataset's, each by `Metadata.order`.
    """
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    Prefix = apps.get_model("vitrina_structure", "Prefix")
    PrefixElement = apps.get_model("vitrina_structure", "PrefixElement")
    PrefixElementTranslation = apps.get_model("vitrina_structure", "PrefixElementTranslation")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    def content_type(app_label, model):
        return ContentType.objects.get_or_create(app_label=app_label, model=model)[0]

    prefix_ct = content_type("vitrina_structure", "prefix")
    structure_ct = content_type("vitrina_datasets", "datasetstructure")
    dataset_ct = content_type("vitrina_datasets", "dataset")
    header_ct = content_type("vitrina_structure", "datasetheader")
    element_ct = content_type("vitrina_structure", "prefixelement")

    # The header row of each version: the owner of the dataset's prefixes. A version with none has no prefix row.
    header_uuid = dict(
        VersionElement.objects.filter(element_type_id=header_ct.pk, current_id__isnull=False).values_list(
            "version_id", "uuid"
        )
    )
    # The owner of each legacy Prefix row: the structure or the dataset it belongs to.
    owner_ct = dict(Prefix.objects.values_list("pk", "content_type_id"))

    entries = []  # (version, rank, Metadata order, pk, owner uuid, Metadata)
    rows = (
        Metadata.objects.filter(content_type_id=prefix_ct.pk, metadata_version__isnull=False)
        .select_related("status")
        .order_by("metadata_version_id", F("order").asc(nulls_last=True), "pk")
    )
    for meta in rows:
        version_id = meta.metadata_version_id
        if owner_ct.get(meta.object_id) == structure_ct.pk:
            rank, owner = STRUCTURE_RANK, ""
        elif owner_ct.get(meta.object_id) == dataset_ct.pk and version_id in header_uuid:
            rank, owner = DATASET_RANK, header_uuid[version_id]
        else:
            continue
        order = meta.order if meta.order is not None else float("inf")
        entries.append((version_id, rank, order, meta.pk, owner, meta))
    entries.sort(key=lambda entry: entry[:4])

    top_index = {
        row["version_id"]: row["top"] or 0
        for row in VersionElement.objects.values("version_id").annotate(top=Max("index"))
    }
    next_index = {}
    seen = set()  # (version, uuid): one row per uuid per version
    elements = {}  # content key -> PrefixElement pk, so identical content is one variation
    for version_id, _rank, _order, _pk, owner, meta in entries:
        if (version_id, meta.uuid) in seen:
            continue
        seen.add((version_id, meta.uuid))
        values = {
            "name": meta.name or "",
            "uri": meta.uri or "",
            "owner_uuid": owner,
            "ref": meta.ref or "",
            "source": meta.source or "",
            "status": meta.status.codename if meta.status_id is not None else "",
            "level_given": meta.level_given,
        }
        title = meta.title or ""
        description = meta.description or ""
        key = (meta.uuid, tuple(values.items()), title, description)
        if key not in elements:
            element = PrefixElement.objects.create(uuid=meta.uuid, **values)
            if title or description:
                PrefixElementTranslation.objects.create(
                    master=element, language_code=LANGUAGE, title=title, description=description
                )
            elements[key] = element.pk
        if version_id not in next_index:
            next_index[version_id] = top_index.get(version_id, 0)
        next_index[version_id] += 1
        VersionElement.objects.create(
            version_id=version_id,
            element_type_id=element_ct.pk,
            uuid=meta.uuid,
            current_id=elements[key],
            previous_id=None,
            kind="MINOR",
            origin_id=version_id,
            index=next_index[version_id],
        )


def remove_prefixes(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    PrefixElement = apps.get_model("vitrina_structure", "PrefixElement")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    types = ContentType.objects.filter(app_label="vitrina_structure", model="prefixelement").values_list(
        "pk", flat=True
    )
    VersionElement.objects.filter(element_type_id__in=types).delete()
    PrefixElement.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_structure", "0044_prefix_element"),
    ]

    operations = [
        migrations.RunPython(backfill_prefixes, remove_prefixes),
    ]
