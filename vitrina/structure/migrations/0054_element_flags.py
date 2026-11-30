from django.db import migrations, models

# Spec 6.2, 6.8 Phase 3, task 35-1-02e: the keys of a reference (`PropertyList`), and the resource and the parameterized
# flag of a model (`Model.distribution`, `Model.is_parameterized`), are copied from the legacy rows of each version into
# the element rows. The rules of `vitrina/structure/services.py` (`_write_ref_props`, `_link_models_to_distribution`) are
# copied here. An element row shared by versions takes the first value any of them has, as 0037 shares rows.


def backfill_element_flags(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    Model = apps.get_model("vitrina_structure", "Model")
    PropertyList = apps.get_model("vitrina_structure", "PropertyList")
    ModelElement = apps.get_model("vitrina_structure", "ModelElement")
    PropertyElement = apps.get_model("vitrina_structure", "PropertyElement")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    def content_type(app_label: str, model: str) -> int:
        return ContentType.objects.get_or_create(app_label=app_label, model=model)[0].pk

    model_ct = content_type("vitrina_structure", "model")
    property_ct = content_type("vitrina_structure", "property")
    distribution_ct = content_type("vitrina_resources", "datasetdistribution")
    model_element_ct = content_type("vitrina_structure", "modelelement")
    property_element_ct = content_type("vitrina_structure", "propertyelement")

    # The legacy row of each element of each version: (version, content type, uuid) -> object id.
    legacy = {
        (version_id, ct_id, uuid): object_id
        for version_id, ct_id, uuid, object_id in Metadata.objects.filter(
            content_type_id__in=[model_ct, property_ct], metadata_version__isnull=False
        ).values_list("metadata_version_id", "content_type_id", "uuid", "object_id")
    }

    # The model row of each version: its resource's uuid in that version ("" for none) and its parameterized flag.
    resource_uuid = {
        (version_id, object_id): uuid
        for version_id, object_id, uuid in Metadata.objects.filter(
            content_type_id=distribution_ct, metadata_version__isnull=False
        ).values_list("metadata_version_id", "object_id", "uuid")
    }
    model_flags = {
        pk: (distribution_id, is_parameterized)
        for pk, distribution_id, is_parameterized in Model.objects.values_list(
            "pk", "distribution_id", "is_parameterized"
        )
    }
    model_values: dict[int, tuple[str, bool]] = {}
    for version_id, uuid, element_id in VersionElement.objects.filter(
        element_type_id=model_element_ct, current_id__isnull=False
    ).values_list("version_id", "uuid", "current_id"):
        object_id = legacy.get((version_id, model_ct, uuid))
        if object_id not in model_flags:
            continue
        distribution_id, is_parameterized = model_flags[object_id]
        distribution = resource_uuid.get((version_id, distribution_id), "") if distribution_id else ""
        old_distribution, old_flag = model_values.get(element_id, ("", False))
        model_values[element_id] = (old_distribution or distribution, old_flag or is_parameterized)
    for element_id, (distribution, is_parameterized) in model_values.items():
        ModelElement.objects.filter(pk=element_id).update(
            distribution_uuid=distribution, is_parameterized=is_parameterized
        )

    # The names of the keys of each reference, in order, as `PropertyList` has them: only the keys that resolve.
    names = {
        (version_id, object_id): name
        for version_id, object_id, name in Metadata.objects.filter(
            content_type_id=property_ct, metadata_version__isnull=False
        ).values_list("metadata_version_id", "object_id", "name")
    }
    keys: dict[tuple[int, int], list[str]] = {}
    for version_id, object_id, property_id in (
        PropertyList.objects.filter(content_type_id=property_ct, metadata_version__isnull=False)
        .order_by("order", "pk")
        .values_list("metadata_version_id", "object_id", "property_id")
    ):
        if (name := names.get((version_id, property_id))) is not None:
            keys.setdefault((version_id, object_id), []).append(name)
    property_values: dict[int, str] = {}
    for version_id, uuid, element_id in VersionElement.objects.filter(
        element_type_id=property_element_ct, current_id__isnull=False
    ).values_list("version_id", "uuid", "current_id"):
        object_id = legacy.get((version_id, property_ct, uuid))
        if names_of := keys.get((version_id, object_id)):
            property_values.setdefault(element_id, ", ".join(names_of))
    for element_id, ref_props in property_values.items():
        PropertyElement.objects.filter(pk=element_id).update(ref_props=ref_props)


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0053_version_element_name_constraints"),
    ]

    operations = [
        migrations.AddField(
            model_name="modelelement",
            name="distribution_uuid",
            field=models.CharField(blank=True, default="", max_length=255, verbose_name="Pateikties id"),
        ),
        migrations.AddField(
            model_name="modelelement",
            name="is_parameterized",
            field=models.BooleanField(default=False, verbose_name="Parametrizuotas"),
        ),
        migrations.AddField(
            model_name="propertyelement",
            name="ref_props",
            field=models.CharField(blank=True, default="", max_length=255, verbose_name="Ryšio savybės"),
        ),
        migrations.RunPython(backfill_element_flags, migrations.RunPython.noop),
    ]
