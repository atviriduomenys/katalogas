import json
import uuid

from django.conf import settings
from django.db import migrations
from django.db.models import F, Max

# Spec 6.2, 6.8 Phase 3, task 31: one BaseElement per distinct base content and owner, and a root VersionElement per
# base of each version. Old versions are drafts, so each row's origin is the version. The rules of
# `vitrina/structure/services.py` (`BASE_NAMESPACE`, `base_element_uuid`, `_base_uuid_for`) are copied here, as in 0035,
# 0037, 0039 and 0041.

BASE_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://data.gov.lt/katalogas/base")

# The `Metadata` integer codes, as the import reads and the export writes them.
ACCESS = {0: "private", 1: "protected", 2: "public", 3: "open"}

# `Metadata.title` and `description` have no language. The import wrote them in the UI language, so this is the
# language of the backfill (an assumption, as in 6.9).
LANGUAGE = settings.LANGUAGE_CODE


def base_element_uuid(owner_uuid: str, base_uuid: str) -> str:
    return str(uuid.uuid5(BASE_NAMESPACE, json.dumps([owner_uuid, base_uuid])))


def backfill_bases(apps, schema_editor):
    """A base is kept for each model of the version that has one, and whose model has a row in the version.

    Models that share one legacy Base row in a version are processed in the order of their model rows, as the import
    does: the first keeps the uuid of the Base row, and each later one gets a uuid of its own. The index of a base is
    after the highest index of its version, so the earlier elements keep theirs.
    """
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    Model = apps.get_model("vitrina_structure", "Model")
    Base = apps.get_model("vitrina_structure", "Base")
    BaseElement = apps.get_model("vitrina_structure", "BaseElement")
    BaseElementTranslation = apps.get_model("vitrina_structure", "BaseElementTranslation")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    def content_type(app_label, model):
        return ContentType.objects.get_or_create(app_label=app_label, model=model)[0]

    model_ct = content_type("vitrina_structure", "model")
    base_ct = content_type("vitrina_structure", "base")
    model_element_ct = content_type("vitrina_structure", "modelelement")
    base_element_ct = content_type("vitrina_structure", "baseelement")

    # The uuid of each model per version: the first Metadata row of the model, as the legacy render reads it.
    model_uuid = {}
    models_meta = (
        Metadata.objects.filter(content_type_id=model_ct.pk, metadata_version__isnull=False)
        .order_by(F("order").asc(nulls_last=True), "pk")
        .values_list("object_id", "metadata_version_id", "uuid")
    )
    for object_id, version_id, uuid_ in models_meta:
        model_uuid.setdefault((object_id, version_id), uuid_)

    # The index of each model's row in its version. A model with no row there has no base in the render.
    model_rank = {
        (version_id, uuid_): index or 0
        for version_id, uuid_, index in VersionElement.objects.filter(
            element_type_id=model_element_ct.pk, current_id__isnull=False
        ).values_list("version_id", "uuid", "index")
    }

    # The first Metadata row of each legacy Base per version, and its uuid.
    base_meta = {}
    bases_meta = Metadata.objects.filter(content_type_id=base_ct.pk, metadata_version__isnull=False).order_by(
        F("order").asc(nulls_last=True), "pk"
    )
    for meta in bases_meta:
        base_meta.setdefault((meta.object_id, meta.metadata_version_id), meta)

    # The owners of each base in each version, in the order of the import (the model's index, then its pk).
    owners = []  # (version, base uuid, model index, model pk, model uuid, legacy Base pk)
    for model_pk, base_pk, version_id in Model.objects.filter(
        base__isnull=False, metadata_version__isnull=False
    ).values_list("pk", "base_id", "metadata_version_id"):
        owner = model_uuid.get((model_pk, version_id))
        if owner is None or (version_id, owner) not in model_rank:
            continue
        meta = base_meta.get((base_pk, version_id))
        if meta is None:
            continue
        owners.append((version_id, meta.uuid, model_rank[(version_id, owner)], model_pk, owner, base_pk))
    owners.sort(key=lambda entry: entry[:4])

    top_index = {
        row["version_id"]: row["top"] or 0
        for row in VersionElement.objects.values("version_id").annotate(top=Max("index"))
    }
    next_index = {}
    seen = set()  # (version, element uuid): one row per uuid per version
    elements = {}  # content key -> BaseElement pk, so identical content is one variation
    holder = {}  # (version, base uuid) -> the owner that holds the uuid
    for version_id, base_uuid, _rank, _pk, owner, base_pk in owners:
        if (version_id, base_uuid) not in holder:
            holder[(version_id, base_uuid)] = owner
        element_uuid = base_uuid if holder[(version_id, base_uuid)] == owner else base_element_uuid(owner, base_uuid)
        if (version_id, element_uuid) in seen:
            continue
        seen.add((version_id, element_uuid))

        meta = base_meta[(base_pk, version_id)]
        values = {
            "name": meta.name or "",
            "uri": meta.uri or "",
            "model_uuid": owner,
            "ref": meta.ref or "",
            "source": meta.source or "",
            "prepare": meta.prepare or "",
            "level_given": meta.level_given,
            "access": ACCESS.get(meta.access, ""),
        }
        title = meta.title or ""
        description = meta.description or ""
        key = (element_uuid, tuple(values.items()), title, description)
        if key not in elements:
            element = BaseElement.objects.create(uuid=element_uuid, **values)
            if title or description:
                BaseElementTranslation.objects.create(
                    master=element, language_code=LANGUAGE, title=title, description=description
                )
            elements[key] = element.pk
        if version_id not in next_index:
            next_index[version_id] = top_index.get(version_id, 0)
        next_index[version_id] += 1
        VersionElement.objects.create(
            version_id=version_id,
            element_type=base_element_ct,
            uuid=element_uuid,
            current_id=elements[key],
            previous_id=None,
            kind="MINOR",
            origin_id=version_id,
            index=next_index[version_id],
        )


def remove_bases(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    BaseElement = apps.get_model("vitrina_structure", "BaseElement")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    types = ContentType.objects.filter(app_label="vitrina_structure", model="baseelement").values_list("pk", flat=True)
    VersionElement.objects.filter(element_type_id__in=types).delete()
    BaseElement.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_structure", "0042_base_element"),
    ]

    operations = [
        migrations.RunPython(backfill_bases, remove_bases),
    ]
