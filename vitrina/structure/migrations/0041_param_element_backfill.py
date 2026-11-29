import json
import uuid

from django.conf import settings
from django.db import migrations
from django.db.models import F, Max

# Spec 6.2, 6.8 Phase 3, task 30: one ParamElement per param and one ParamItemElement per distinct item content, and a root
# VersionElement per param and item of each version. Old versions are drafts, so each row's origin is the version.
# The rules of `vitrina/structure/services.py` (`PARAM_NAMESPACE`, `param_uuid`) are copied here, as in 0035, 0037 and 0039.

PARAM_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://data.gov.lt/katalogas/param")

# The `Metadata` integer codes, as the import reads and the export writes them.
ACCESS = {0: "private", 1: "protected", 2: "public", 3: "open"}
VISIBILITY = {0: "private", 1: "protected", 2: "package", 3: "public"}

# `Metadata.title` and `description` have no language. The import wrote them in the UI language, so this is the language
# of the backfill (an assumption, as in 6.9).
LANGUAGE = settings.LANGUAGE_CODE

# The owners of a param: a dataset, a model, or a resource (a distribution). Their Metadata rows carry the owner's uuid.
OWNER_MODELS = [
    ("vitrina_datasets", "dataset"),
    ("vitrina_structure", "model"),
    ("vitrina_resources", "datasetdistribution"),
]


def param_uuid(owner_uuid: str, name: str) -> str:
    return str(uuid.uuid5(PARAM_NAMESPACE, json.dumps([owner_uuid, name])))


def backfill_params(apps, schema_editor):
    """A param is kept when its owner has a row in the version, and it has an item there. A param with no item in the
    version gets no row, as the legacy render writes nothing for it.

    The index of an item is after the highest index of its version, so the header, models, properties and enum items keep
    theirs. The items follow in the order of their owner's index, then the legacy param and item pk, which is the order the
    legacy render writes. The param has no index: it is not a row of the document (spec 6.2).
    """
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    Param = apps.get_model("vitrina_structure", "Param")
    ParamItem = apps.get_model("vitrina_structure", "ParamItem")
    ParamElement = apps.get_model("vitrina_structure", "ParamElement")
    ParamItemElement = apps.get_model("vitrina_structure", "ParamItemElement")
    ParamItemElementTranslation = apps.get_model("vitrina_structure", "ParamItemElementTranslation")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    def content_type(app_label, model):
        return ContentType.objects.get_or_create(app_label=app_label, model=model)[0]

    owner_types = [content_type(app_label, model).pk for app_label, model in OWNER_MODELS]
    resource_ct_id = content_type("vitrina_resources", "datasetdistribution").pk
    item_ct = content_type("vitrina_structure", "paramitem")
    param_element_ct = content_type("vitrina_structure", "paramelement")
    item_element_ct = content_type("vitrina_structure", "paramitemelement")

    # The uuid of each owner per version: the first Metadata row of the owner, as the legacy render reads it.
    owner_uuid = {}
    owners = (
        Metadata.objects.filter(content_type_id__in=owner_types, metadata_version__isnull=False)
        .order_by(F("order").asc(nulls_last=True), "pk")
        .values_list("content_type_id", "object_id", "metadata_version_id", "uuid")
    )
    for content_type_id, object_id, version_id, uuid_ in owners:
        owner_uuid.setdefault((content_type_id, object_id, version_id), uuid_)

    # The index of each owner's row in its version. A dataset or a model with no row there has no params in the render, and
    # a resource has no row yet (task 34), so it is kept.
    owner_index = {
        (version_id, uuid_): index or 0
        for version_id, uuid_, index in VersionElement.objects.filter(current_id__isnull=False).values_list(
            "version_id", "uuid", "index"
        )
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
    for item in ParamItem.objects.filter(metadata_version__isnull=False, param__isnull=False).order_by("pk"):
        items_of.setdefault(item.param_id, []).append(item)

    params = []  # (version, owner rank, legacy param pk, owner uuid, name, [(item, meta)])
    for param in Param.objects.filter(metadata_version__isnull=False).order_by("pk"):
        version_id = param.metadata_version_id
        owner = owner_uuid.get((param.content_type_id, param.object_id, version_id))
        if owner is None or (param.content_type_id != resource_ct_id and (version_id, owner) not in owner_index):
            continue
        items = []
        for item in items_of.get(param.pk, []):
            meta = item_meta.get((item.pk, version_id))
            if item.metadata_version_id == version_id and meta is not None:
                items.append((item, meta))
        if items:
            rank = owner_index.get((version_id, owner), 0)
            params.append((version_id, rank, param.pk, owner, param.name, items))
    params.sort(key=lambda entry: entry[:3])

    top_index = {
        row["version_id"]: row["top"] or 0
        for row in VersionElement.objects.values("version_id").annotate(top=Max("index"))
    }
    next_index = {}
    param_pk = {}  # param uuid -> ParamElement pk, so identical params are one variation
    elements = {}  # item content key -> ParamItemElement pk, so identical content is one variation
    seen_params = set()  # (version, param uuid)
    seen_items = set()  # (version, item uuid): one row per item per version
    for version_id, _rank, _pk, owner, name, items in params:
        uuid_ = param_uuid(owner, name)
        if (version_id, uuid_) not in seen_params:
            seen_params.add((version_id, uuid_))
            if uuid_ not in param_pk:
                param_pk[uuid_] = ParamElement.objects.create(uuid=uuid_, name=name, owner_uuid=owner).pk
            VersionElement.objects.create(
                version_id=version_id,
                element_type=param_element_ct,
                uuid=uuid_,
                current_id=param_pk[uuid_],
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
                "param_uuid": uuid_,
                "ref": meta.ref or "",
                "source": meta.source or "",
                "prepare": meta.prepare or "",
                "level_given": meta.level_given,
                "count": meta.count,
                "status": meta.status.codename if meta.status_id is not None else "",
                "access": ACCESS.get(meta.access, ""),
                "visibility": VISIBILITY.get(meta.visibility, ""),
                "eli": meta.eli or "",
            }
            title = meta.title or ""
            description = meta.description or ""
            key = (meta.uuid, tuple(values.items()), title, description)
            if key not in elements:
                element = ParamItemElement.objects.create(uuid=meta.uuid, **values)
                if title or description:
                    ParamItemElementTranslation.objects.create(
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


def remove_params(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    ParamElement = apps.get_model("vitrina_structure", "ParamElement")
    ParamItemElement = apps.get_model("vitrina_structure", "ParamItemElement")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    types = ContentType.objects.filter(
        app_label="vitrina_structure", model__in=["paramelement", "paramitemelement"]
    ).values_list("pk", flat=True)
    VersionElement.objects.filter(element_type_id__in=types).delete()
    ParamItemElement.objects.all().delete()
    ParamElement.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_structure", "0040_param_element"),
    ]

    operations = [
        migrations.RunPython(backfill_params, remove_params),
    ]
