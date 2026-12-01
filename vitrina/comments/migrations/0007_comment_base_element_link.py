import json
import uuid

from django.db import migrations

# Spec 6.2, D-055, task 35-1-13 subtask 02: a base comment is linked to the `StructureComment` row of its own base row, not
# to the base row (0006 linked the base row, which has no prepare and uri). The row is `comment_uuid(base row uuid, rank)`,
# the uuid that migration 0051 gives the comment under each base row of its legacy base. A comment with no such row stays
# null. No row is created or deleted.

# Copied from `vitrina/structure/services.py` and migration 0051, as 0051 copies its rules: a migration does not import live code.
COMMENT_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://data.gov.lt/katalogas/comment")


def comment_uuid(parent_uuid: str, position: int) -> str:
    return str(uuid.uuid5(COMMENT_NAMESPACE, json.dumps([parent_uuid, position])))


def backfill_base_element_link(apps, schema_editor=None):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Comment = apps.get_model("vitrina_comments", "Comment")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    Model = apps.get_model("vitrina_structure", "Model")
    BaseElement = apps.get_model("vitrina_structure", "BaseElement")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    def content_type(app_label: str, model: str) -> int:
        return ContentType.objects.get_or_create(app_label=app_label, model=model)[0].pk

    comment_ct = content_type("vitrina_comments", "comment")
    base_ct = content_type("vitrina_structure", "base")
    model_ct = content_type("vitrina_structure", "model")
    base_element_ct = content_type("vitrina_structure", "baseelement")
    structure_comment_ct = content_type("vitrina_structure", "structurecomment")
    element_ct = content_type("vitrina_structure", "versionelement")

    # The `StructureComment` row of each (version, uuid).
    rows: dict[tuple[int, str], int] = {}
    for pk, version_id, uuid_ in (
        VersionElement.objects.filter(element_type_id=structure_comment_ct)
        .order_by("pk")
        .values_list("pk", "version_id", "uuid")
    ):
        rows.setdefault((version_id, uuid_), pk)

    # The legacy base of each base comment, and its `Metadata` rows (one per version), by pk.
    base_of = dict(Comment.objects.filter(type="STRUCTURE", content_type_id=base_ct).values_list("pk", "object_id"))
    comment_rows = [
        row
        for row in Metadata.objects.filter(content_type_id=comment_ct, metadata_version__isnull=False)
        .order_by("pk")
        .values_list("pk", "object_id", "metadata_version_id", "order")
        if row[1] in base_of
    ]

    # The rank of each comment among the comments of its legacy base in a version: ascending order, nulls last, then pk,
    # one number per distinct order (as 0051).
    ranks: dict[int, int] = {}
    positions: dict[tuple, int] = {}
    counts: dict[tuple, int] = {}
    for pk, comment_id, version_id, order in sorted(
        comment_rows, key=lambda row: (row[3] is None, row[3] or 0, row[0])
    ):
        group = (version_id, base_of[comment_id])
        position = (group, order if order is not None else ("pk", pk))
        if position not in positions:
            counts[group] = counts.get(group, 0) + 1
            positions[position] = counts[group]
        ranks[pk] = positions[position]

    # The base rows of each legacy base in a version: a base row whose model has that base (by pk, as 0051).
    model_base = dict(Model.objects.values_list("pk", "base_id"))
    base_of_model: dict[tuple, int] = {}
    for version_id, uuid_, object_id in (
        Metadata.objects.filter(content_type_id=model_ct, metadata_version__isnull=False)
        .order_by("pk")
        .values_list("metadata_version_id", "uuid", "object_id")
    ):
        if model_base.get(object_id) is not None:
            base_of_model.setdefault((version_id, uuid_), model_base[object_id])
    model_uuid = dict(BaseElement.objects.values_list("pk", "model_uuid"))
    candidates: dict[tuple[int, int], list[str]] = {}
    for version_id, current_id, uuid_ in (
        VersionElement.objects.filter(element_type_id=base_element_ct, current_id__isnull=False)
        .order_by("pk")
        .values_list("version_id", "current_id", "uuid")
    ):
        legacy = base_of_model.get((version_id, model_uuid.get(current_id)))
        if legacy is not None:
            candidates.setdefault((version_id, legacy), []).append(uuid_)

    # The first candidate base row whose `StructureComment` row of the comment's rank exists in the version.
    links: dict[int, int] = {}
    for pk, comment_id, version_id, _order in comment_rows:
        for base_uuid in candidates.get((version_id, base_of[comment_id]), []):
            link = rows.get((version_id, comment_uuid(base_uuid, ranks[pk])))
            if link is not None:
                links.setdefault(comment_id, link)
                break

    for comment_id in {row[1] for row in comment_rows}:
        link = links.get(comment_id)
        Comment.objects.filter(pk=comment_id).update(
            element_type_id=element_ct if link is not None else None, element_id=link
        )


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_comments", "0006_comment_element_link"),
        ("vitrina_structure", "0055_distribution_element_uuid_backfill"),
    ]

    operations = [
        migrations.RunPython(backfill_base_element_link, migrations.RunPython.noop),
    ]
