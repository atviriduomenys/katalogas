from django.conf import settings
from django.db import migrations
from django.db.models import F, Max

# Spec 6.2, 6.8 Phase 3, task 34: one DistributionElement per distinct resource content, and a root VersionElement per
# resource row of each version. Old versions are drafts, so each row's origin is the version. The rules of
# `vitrina/structure/services.py` (`_load_distribution_element`) are copied here, as in 0035 to 0047.

# The texts of a resource are the distribution's translations, which the export writes (spec 6.9). The import wrote them
# in the UI language, so this is the language of the backfill (an assumption, as in 6.9).
LANGUAGE = settings.LANGUAGE_CODE

# The `Metadata` integer codes, as the import reads and the export writes them.
ACCESS = {0: "private", 1: "protected", 2: "public", 3: "open"}


def backfill_distributions(apps, schema_editor):
    """A resource row for each `Metadata` row of a distribution whose distribution row still exists.

    The rows follow the `Metadata.order` of their distribution, nulls last, and take their index after the highest index
    of their version, so the earlier elements keep theirs. A distribution with no `Metadata` row (the implicit UAPI
    resource, spec 6.9) gets none.
    """
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    DatasetDistribution = apps.get_model("vitrina_resources", "DatasetDistribution")
    DatasetDistributionTranslation = apps.get_model("vitrina_resources", "DatasetDistributionTranslation")
    DistributionElement = apps.get_model("vitrina_structure", "DistributionElement")
    DistributionElementTranslation = apps.get_model("vitrina_structure", "DistributionElementTranslation")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    distribution_ct = ContentType.objects.get_or_create(
        app_label="vitrina_resources", model="datasetdistribution"
    )[0]
    distribution_element_ct = ContentType.objects.get_or_create(
        app_label="vitrina_structure", model="distributionelement"
    )[0]

    # The texts of each distribution: the backfill language's when it has one, else the first non-empty of the others.
    # A `values` read: an `.only()` queryset of the translation table recurses in parler's deferred loading.
    texts: dict[int, dict[str, str]] = {}
    rows = DatasetDistributionTranslation.objects.order_by("master_id", "pk").values(
        "master_id", "language_code", "title", "description"
    )
    for row in rows:
        text = texts.setdefault(row["master_id"], {"title": "", "description": ""})
        if row["language_code"] == LANGUAGE:
            text["title"] = row["title"]
            text["description"] = row["description"]
        else:
            if not text["title"]:
                text["title"] = row["title"]
            if not text["description"]:
                text["description"] = row["description"]

    distributions = set(DatasetDistribution.objects.values_list("pk", flat=True))

    metas = Metadata.objects.filter(content_type_id=distribution_ct.pk, metadata_version__isnull=False).order_by(
        F("order").asc(nulls_last=True), "pk"
    )

    top_index = {
        row["version_id"]: row["top"] or 0
        for row in VersionElement.objects.values("version_id").annotate(top=Max("index"))
    }
    next_index: dict[int, int] = {}
    seen: set[tuple[int, str]] = set()  # (version, uuid): one row per uuid per version
    elements: dict[tuple, int] = {}  # content key -> DistributionElement pk, so identical content is one variation
    for meta in metas.iterator():
        if meta.object_id not in distributions:
            continue
        version_id = meta.metadata_version_id
        if (version_id, meta.uuid) in seen:
            continue
        seen.add((version_id, meta.uuid))
        text = texts.get(meta.object_id, {"title": "", "description": ""})
        values = {
            "name": meta.name or "",
            "uri": meta.uri or "",
            "type": meta.type or "",
            "ref": meta.ref or "",
            "source": meta.source or "",
            "prepare": meta.prepare or "",
            "level_given": meta.level_given,
            "access": ACCESS.get(meta.access, ""),
        }
        title = text["title"]
        description = text["description"]
        key = (meta.uuid, tuple(values.items()), title, description)
        if key not in elements:
            element = DistributionElement.objects.create(uuid=meta.uuid, **values)
            if title or description:
                DistributionElementTranslation.objects.create(
                    master=element, language_code=LANGUAGE, title=title, description=description
                )
            elements[key] = element.pk
        if version_id not in next_index:
            next_index[version_id] = top_index.get(version_id, 0)
        next_index[version_id] += 1
        VersionElement.objects.create(
            version_id=version_id,
            element_type_id=distribution_element_ct.pk,
            uuid=meta.uuid,
            current_id=elements[key],
            previous_id=None,
            kind="MINOR",
            origin_id=version_id,
            index=next_index[version_id],
        )


def remove_distributions(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    DistributionElement = apps.get_model("vitrina_structure", "DistributionElement")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    types = ContentType.objects.filter(app_label="vitrina_structure", model="distributionelement").values_list(
        "pk", flat=True
    )
    VersionElement.objects.filter(element_type_id__in=types).delete()
    DistributionElement.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_structure", "0048_distributionelement_distributionelementtranslation"),
        ("vitrina_resources", "0019_alter_datasetdistribution_dataset"),
    ]

    operations = [
        migrations.RunPython(backfill_distributions, remove_distributions),
    ]
