from django.db import migrations

# Spec 6.9, task 35-1-17 unit 05, D-077: each scope element gets the `eli` of the `Metadata` row of its version (the uuid of
# the element, the lowest pk). A variation holds one `eli`: a version whose value differs from the one its variation holds
# gets a copy of the variation with its value. No other row changes.


def backfill_eli(apps, schema_editor=None):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    ModelScopeElement = apps.get_model("vitrina_structure", "ModelScopeElement")
    ModelScopeElementTranslation = apps.get_model("vitrina_structure", "ModelScopeElementTranslation")

    scope_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="modelscope")[0]
    element_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="modelscopeelement")[0]

    eli_of: dict[tuple[int, str], str] = {}
    for version_id, uuid_, eli in (
        Metadata.objects.filter(content_type_id=scope_ct.pk, metadata_version__isnull=False)
        .order_by("pk")
        .values_list("metadata_version_id", "uuid", "eli")
    ):
        eli_of.setdefault((version_id, uuid_), eli or "")

    held: dict[int, str] = {}  # element pk -> the `eli` of the variation (the first version that uses it keeps it)
    copies: dict[tuple[int, str], int] = {}  # (element pk, eli) -> the copy pk
    rows = VersionElement.objects.filter(element_type_id=element_ct.pk, current_id__isnull=False).order_by("pk")
    for row_pk, version_id, uuid_, element_pk in rows.values_list("pk", "version_id", "uuid", "current_id"):
        wanted = eli_of.get((version_id, uuid_), "")
        if element_pk not in held:
            held[element_pk] = wanted
            if wanted:
                ModelScopeElement.objects.filter(pk=element_pk).update(eli=wanted)
        elif held[element_pk] != wanted:
            if (element_pk, wanted) not in copies:
                copies[(element_pk, wanted)] = _copy(
                    element_pk, wanted, ModelScopeElement, ModelScopeElementTranslation
                )
            VersionElement.objects.filter(pk=row_pk).update(current_id=copies[(element_pk, wanted)])


def _copy(element_pk: int, eli: str, ModelScopeElement, ModelScopeElementTranslation) -> int:
    source = ModelScopeElement.objects.get(pk=element_pk)
    translations = list(ModelScopeElementTranslation.objects.filter(master_id=element_pk))
    source.pk = None
    source.eli = eli
    source.save()
    for translation in translations:
        ModelScopeElementTranslation.objects.create(
            master_id=source.pk,
            language_code=translation.language_code,
            title=translation.title,
            description=translation.description,
        )
    return source.pk


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0068_modelscopeelement_eli"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(backfill_eli, migrations.RunPython.noop),
    ]
