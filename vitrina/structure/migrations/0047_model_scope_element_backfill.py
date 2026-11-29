from django.conf import settings
from django.db import migrations
from django.db.models import F, Max

# Spec 6.2, 6.8 Phase 3, task 33: one ModelScopeElement per distinct scope content, and a root VersionElement per scope of
# each version. Old versions are drafts, so each row's origin is the version. The rules of
# `vitrina/structure/services.py` (`_load_scopes`, `_load_scope_element`) are copied here, as in 0035 to 0045.

# `Metadata.title` and `description` have no language. The import wrote them in the UI language, so this is the language
# of the backfill (an assumption, as in 6.9).
LANGUAGE = settings.LANGUAGE_CODE

# The `Metadata` integer codes, as the import reads and the export writes them.
ACCESS = {0: "private", 1: "protected", 2: "public", 3: "open"}


def backfill_scopes(apps, schema_editor):
    """A scope is kept for each scope row of a version whose model has a row in the version, and whose ref is not empty.

    The scopes follow their model in the order of the import: the model's index, then the scope's `Metadata.order`. The
    index of a scope is after the highest index of its version, so the earlier elements keep theirs.
    """
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    ModelScope = apps.get_model("vitrina_structure", "ModelScope")
    ModelScopeElement = apps.get_model("vitrina_structure", "ModelScopeElement")
    ModelScopeElementTranslation = apps.get_model("vitrina_structure", "ModelScopeElementTranslation")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    def content_type(app_label, model):
        return ContentType.objects.get_or_create(app_label=app_label, model=model)[0]

    model_ct = content_type("vitrina_structure", "model")
    scope_ct = content_type("vitrina_structure", "modelscope")
    model_element_ct = content_type("vitrina_structure", "modelelement")
    scope_element_ct = content_type("vitrina_structure", "modelscopeelement")

    # The uuid of each model per version: the first Metadata row of the model, as the legacy render reads it.
    model_uuid = {}
    models_meta = (
        Metadata.objects.filter(content_type_id=model_ct.pk, metadata_version__isnull=False)
        .order_by(F("order").asc(nulls_last=True), "pk")
        .values_list("object_id", "metadata_version_id", "uuid")
    )
    for object_id, version_id, uuid_ in models_meta:
        model_uuid.setdefault((object_id, version_id), uuid_)

    # The index of each model's row in its version. A scope of a model with no row there is not in the render.
    model_rank = {
        (version_id, uuid_): index or 0
        for version_id, uuid_, index in VersionElement.objects.filter(
            element_type_id=model_element_ct.pk, current_id__isnull=False
        ).values_list("version_id", "uuid", "index")
    }

    # The first Metadata row of each legacy ModelScope per version, and its uuid.
    scope_meta = {}
    scopes_meta = Metadata.objects.filter(content_type_id=scope_ct.pk, metadata_version__isnull=False).order_by(
        F("order").asc(nulls_last=True), "pk"
    )
    for meta in scopes_meta:
        scope_meta.setdefault((meta.object_id, meta.metadata_version_id), meta)

    # The scopes of each version, in the order of the import (the model's index, then the scope's order, then its pk).
    entries = []  # (version, model index, scope order, scope pk, model uuid, Metadata)
    for scope_pk, model_pk, version_id in ModelScope.objects.filter(
        model__isnull=False, metadata_version__isnull=False
    ).values_list("pk", "model_id", "metadata_version_id"):
        owner = model_uuid.get((model_pk, version_id))
        if owner is None or (version_id, owner) not in model_rank:
            continue
        meta = scope_meta.get((scope_pk, version_id))
        if meta is None or not (meta.ref or "").strip():
            continue
        order = meta.order if meta.order is not None else float("inf")
        entries.append((version_id, model_rank[(version_id, owner)], order, meta.pk, owner, meta))
    entries.sort(key=lambda entry: entry[:4])

    top_index = {
        row["version_id"]: row["top"] or 0
        for row in VersionElement.objects.values("version_id").annotate(top=Max("index"))
    }
    next_index = {}
    seen = set()  # (version, uuid): one row per uuid per version
    elements = {}  # content key -> ModelScopeElement pk, so identical content is one variation
    for version_id, _rank, _order, _pk, owner, meta in entries:
        if (version_id, meta.uuid) in seen:
            continue
        seen.add((version_id, meta.uuid))
        values = {
            "name": meta.name or "",
            "uri": meta.uri or "",
            "model_uuid": owner,
            "level_given": meta.level_given,
            "ref": meta.ref or "",
            "prepare": meta.prepare or "",
            "access": ACCESS.get(meta.access, ""),
        }
        title = meta.title or ""
        description = meta.description or ""
        key = (meta.uuid, tuple(values.items()), title, description)
        if key not in elements:
            element = ModelScopeElement.objects.create(uuid=meta.uuid, **values)
            if title or description:
                ModelScopeElementTranslation.objects.create(
                    master=element, language_code=LANGUAGE, title=title, description=description
                )
            elements[key] = element.pk
        if version_id not in next_index:
            next_index[version_id] = top_index.get(version_id, 0)
        next_index[version_id] += 1
        VersionElement.objects.create(
            version_id=version_id,
            element_type_id=scope_element_ct.pk,
            uuid=meta.uuid,
            current_id=elements[key],
            previous_id=None,
            kind="MINOR",
            origin_id=version_id,
            index=next_index[version_id],
        )


def remove_scopes(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    ModelScopeElement = apps.get_model("vitrina_structure", "ModelScopeElement")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    types = ContentType.objects.filter(app_label="vitrina_structure", model="modelscopeelement").values_list(
        "pk", flat=True
    )
    VersionElement.objects.filter(element_type_id__in=types).delete()
    ModelScopeElement.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_structure", "0046_model_scope_element"),
    ]

    operations = [
        migrations.RunPython(backfill_scopes, remove_scopes),
    ]
