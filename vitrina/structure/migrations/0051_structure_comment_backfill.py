import json
import uuid

from django.conf import settings
from django.db import migrations
from django.db.models import F, Max

# Spec 6.2, 6.8 Phase 3, task 35-0-1: one StructureComment per distinct comment content, and a root VersionElement per
# comment of each version. Old versions are drafts, so each row's origin is the version. The rules of
# `vitrina/structure/services.py` (`_load_comments`, `comment_uuid`) are copied here, as in 0035 to 0049.

# The texts of a comment are written in the language the import runs in. The backfill uses the default language, as 0049
# does (an assumption, as in 6.9).
LANGUAGE = settings.LANGUAGE_CODE

# The `Metadata` integer codes, as the import reads and the export writes them.
ACCESS = {0: "private", 1: "protected", 2: "public", 3: "open"}

COMMENT_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://data.gov.lt/katalogas/comment")

# The element table of each legacy parent. A base is resolved apart: its comments go to each base row of its legacy row.
# A dataset comment's parent is the dataset header and is not a row of the document, so it has no index (spec 6.9).
LEGACY_PARENTS = {
    ("vitrina_structure", "model"): ("vitrina_structure", "modelelement"),
    ("vitrina_structure", "property"): ("vitrina_structure", "propertyelement"),
    ("vitrina_resources", "datasetdistribution"): ("vitrina_structure", "distributionelement"),
    ("vitrina_datasets", "dataset"): ("vitrina_structure", "datasetheader"),
}
INDEXED_PARENTS = {"modelelement", "propertyelement", "distributionelement", "baseelement"}


def comment_uuid(parent_uuid: str, position: int) -> str:
    return str(uuid.uuid5(COMMENT_NAMESPACE, json.dumps([parent_uuid, position])))


def backfill_comments(apps, schema_editor):
    """A structure comment row for each `Metadata` row of a structure comment, under the element it was written under.

    A comment's uuid is its parent's uuid and its position, `Metadata.order`, so the rows of one parent take the same
    positions as the import gives them. A legacy base row shared by several models holds the comments of each of them,
    and the rows that repeat a position are one comment, so the base row of each model gets the comments once.
    """
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    Comment = apps.get_model("vitrina_comments", "Comment")
    Model = apps.get_model("vitrina_structure", "Model")
    BaseElement = apps.get_model("vitrina_structure", "BaseElement")
    StructureComment = apps.get_model("vitrina_structure", "StructureComment")
    StructureCommentTranslation = apps.get_model("vitrina_structure", "StructureCommentTranslation")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    def content_type(app_label: str, model: str) -> int:
        return ContentType.objects.get_or_create(app_label=app_label, model=model)[0].pk

    comment_ct = content_type("vitrina_comments", "comment")
    base_ct = content_type("vitrina_structure", "base")
    structure_ct = content_type("vitrina_datasets", "datasetstructure")
    base_element_ct = content_type("vitrina_structure", "baseelement")
    structure_comment_ct = content_type("vitrina_structure", "structurecomment")
    parent_types = {
        content_type(*legacy): content_type(*element) if element else None
        for legacy, element in LEGACY_PARENTS.items()
    }
    element_types = {
        pk: ContentType.objects.get(pk=pk).model for pk in [*parent_types.values(), base_element_ct] if pk is not None
    }

    # The parent's uuid, per version, legacy content type and object: the uuid of its `Metadata` row there.
    parent_uuid = {}
    rows = Metadata.objects.filter(
        content_type_id__in=list(parent_types), metadata_version__isnull=False
    ).order_by("pk")
    for row in rows.values("metadata_version_id", "content_type_id", "object_id", "uuid"):
        key = (row["metadata_version_id"], row["content_type_id"], row["object_id"])
        parent_uuid.setdefault(key, row["uuid"])

    # The legacy base of each model of a version, by the model's uuid, and the base rows of each legacy base.
    model_base = dict(Model.objects.values_list("pk", "base_id"))
    base_of_model = {}
    for row in Metadata.objects.filter(
        content_type_id=content_type("vitrina_structure", "model"), metadata_version__isnull=False
    ).values("metadata_version_id", "uuid", "object_id"):
        if model_base.get(row["object_id"]) is not None:
            base_of_model[(row["metadata_version_id"], row["uuid"])] = model_base[row["object_id"]]
    model_uuid_of_base = dict(BaseElement.objects.values_list("pk", "model_uuid"))
    base_rows = {}
    for row in VersionElement.objects.filter(element_type_id=base_element_ct, current_id__isnull=False).values(
        "version_id", "uuid", "current_id"
    ):
        model_uuid = model_uuid_of_base.get(row["current_id"])
        legacy = base_of_model.get((row["version_id"], model_uuid))
        if legacy is not None:
            base_rows.setdefault((row["version_id"], legacy), []).append(row["uuid"])

    # The structure comments of the legacy rows, grouped under their parent, by position.
    comments = {
        pk: (content_type_id, object_id)
        for pk, content_type_id, object_id in Comment.objects.filter(type="STRUCTURE").values_list(
            "pk", "content_type_id", "object_id"
        )
    }
    groups: dict[tuple, dict] = {}
    comment_rows = (
        Metadata.objects.filter(content_type_id=comment_ct, metadata_version__isnull=False)
        .order_by("metadata_version_id", F("order").asc(nulls_last=True), "pk")
        .values(
            "metadata_version_id",
            "object_id",
            "order",
            "uri",
            "ref",
            "source",
            "prepare",
            "level_given",
            "status__codename",
            "access",
            "title",
            "description",
            "pk",
        )
    )
    for row in comment_rows.iterator():
        if row["object_id"] not in comments:
            continue
        version_id = row["metadata_version_id"]
        content_type_id, object_id = comments[row["object_id"]]
        if content_type_id == base_ct:
            key = (version_id, "base", object_id)
        elif content_type_id == structure_ct:
            key = (version_id, "", None)
        elif content_type_id in parent_types:
            owner = parent_uuid.get((version_id, content_type_id, object_id))
            if owner is None:
                continue
            key = (version_id, owner, parent_types[content_type_id])
        else:
            continue  # an enum's comment is not stored (spec 6.9)
        position = row["order"] if row["order"] is not None else ("pk", row["pk"])
        groups.setdefault(key, {}).setdefault(position, row)

    # A base group is keyed by its legacy base, and goes to each base row of that legacy base (spec 6.2).
    targets: dict[tuple, list] = {}
    for (version_id, owner, third), group in groups.items():
        if owner == "base":
            for base_uuid in base_rows.get((version_id, third), []):
                targets[(version_id, base_uuid, base_element_ct)] = list(group.values())
        else:
            targets[(version_id, owner, third)] = list(group.values())

    top_index = {
        row["version_id"]: row["top"] or 0
        for row in VersionElement.objects.values("version_id").annotate(top=Max("index"))
    }
    next_index: dict[int, int] = {}
    seen: set[tuple[int, str]] = set()  # (version, uuid): one row per uuid per version
    variations: dict[tuple, int] = {}  # content key -> StructureComment pk, so identical content is one variation
    for (version_id, owner, element_type_id), rows_ in targets.items():
        indexed = element_types.get(element_type_id) in INDEXED_PARENTS
        for position, row in enumerate(rows_, 1):
            uuid_ = comment_uuid(owner, position)
            if (version_id, uuid_) in seen:
                continue
            seen.add((version_id, uuid_))
            values = {
                "uri": row["uri"] or "",
                "parent_uuid": owner,
                "parent_element_type_id": element_type_id,
                "ref": row["ref"] or "",
                "source": row["source"] or "",
                "prepare": row["prepare"] or "",
                "level_given": row["level_given"],
                "status": row["status__codename"] or "",
                "access": ACCESS.get(row["access"], ""),
            }
            title = row["title"] or ""
            description = row["description"] or ""
            key = (uuid_, tuple(values.items()), title, description)
            if key not in variations:
                element = StructureComment.objects.create(uuid=uuid_, **values)
                if title or description:
                    StructureCommentTranslation.objects.create(
                        master=element, language_code=LANGUAGE, title=title, description=description
                    )
                variations[key] = element.pk
            index = None
            if indexed:
                if version_id not in next_index:
                    next_index[version_id] = top_index.get(version_id, 0)
                next_index[version_id] += 1
                index = next_index[version_id]
            VersionElement.objects.create(
                version_id=version_id,
                element_type_id=structure_comment_ct,
                uuid=uuid_,
                current_id=variations[key],
                previous_id=None,
                kind="MINOR",
                origin_id=version_id,
                index=index,
            )


def remove_comments(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    StructureComment = apps.get_model("vitrina_structure", "StructureComment")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    types = ContentType.objects.filter(app_label="vitrina_structure", model="structurecomment").values_list(
        "pk", flat=True
    )
    VersionElement.objects.filter(element_type_id__in=types).delete()
    StructureComment.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_comments", "0005_add_property_model_comment_indexes"),
        ("vitrina_structure", "0050_structurecomment"),
    ]

    operations = [
        migrations.RunPython(backfill_comments, remove_comments),
    ]
