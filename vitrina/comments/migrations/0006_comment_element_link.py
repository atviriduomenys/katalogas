import json
import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

# Spec 6.2, 6.8 Phase 3, D-052, D-054, task 35-1-13 subtask 02: a STRUCTURE comment is linked to the `VersionElement` row
# of its own version. The row is found by the comment's `Metadata.uuid` (D-052); when there is none, by the uuid that
# migration 0051 and the import give the comment, `comment_uuid(parent uuid, position)` (D-054); a base comment by the
# base row of its version. A comment with no such row stays null. No row is created or deleted.

# Copied from `vitrina/structure/services.py` and migration 0051, as 0051 copies its rules: a migration does not import live code.
COMMENT_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://data.gov.lt/katalogas/comment")

# The legacy parents of a structure comment, as migration 0051 reads them; a dataset structure comment has owner "".
PARENTS = [
    ("vitrina_structure", "model"),
    ("vitrina_structure", "property"),
    ("vitrina_resources", "datasetdistribution"),
    ("vitrina_datasets", "dataset"),
]


def comment_uuid(parent_uuid: str, position: int) -> str:
    return str(uuid.uuid5(COMMENT_NAMESPACE, json.dumps([parent_uuid, position])))


def backfill_element_link(apps, schema_editor=None):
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
    dataset_structure_ct = content_type("vitrina_datasets", "datasetstructure")
    parent_cts = {content_type(*parent) for parent in PARENTS}
    structure_comment_ct = content_type("vitrina_structure", "structurecomment")
    base_element_ct = content_type("vitrina_structure", "baseelement")
    element_ct = content_type("vitrina_structure", "versionelement")

    # The element row of each (version, uuid) of a structure comment (D-052).
    rows: dict[tuple[int, str], int] = {}
    for pk, version_id, uuid_ in VersionElement.objects.filter(element_type_id=structure_comment_ct).values_list(
        "pk", "version_id", "uuid"
    ):
        rows.setdefault((version_id, uuid_), pk)

    # The legacy content type and object of each structure comment, and its `Metadata` rows (one per version).
    structure = {
        pk: (content_type_id, object_id)
        for pk, content_type_id, object_id in Comment.objects.filter(type="STRUCTURE").values_list(
            "pk", "content_type_id", "object_id"
        )
    }
    comment_rows = list(
        Metadata.objects.filter(content_type_id=comment_ct, metadata_version__isnull=False)
        .order_by("pk")
        .values_list("pk", "object_id", "metadata_version_id", "uuid", "order")
    )

    # The uuid of each parent row of a version, by legacy content type and object (as 0051).
    owner_of: dict[tuple, str] = {}
    for version_id, ct_id, object_id, uuid_ in (
        Metadata.objects.filter(content_type_id__in=parent_cts, metadata_version__isnull=False)
        .order_by("pk")
        .values_list("metadata_version_id", "content_type_id", "object_id", "uuid")
    ):
        owner_of.setdefault((version_id, ct_id, object_id), uuid_)

    # The uuid of each non-base structure comment under its owner: comment_uuid(owner, rank of its order), as 0051 numbers
    # the comments of a parent (ascending order, nulls last, then pk, one number per distinct order).
    numbered: dict[int, str] = {}
    counts: dict[tuple, int] = {}
    positions: dict[tuple, int] = {}
    for pk, comment_id, version_id, _uuid, order in sorted(
        comment_rows, key=lambda row: (row[4] is None, row[4] or 0, row[0])
    ):
        if comment_id not in structure or structure[comment_id][0] == base_ct:
            continue
        ct_id, object_id = structure[comment_id]
        owner = "" if ct_id == dataset_structure_ct else owner_of.get((version_id, ct_id, object_id))
        if owner is None:
            continue
        key = (version_id, owner, order if order is not None else ("pk", pk))
        if key not in positions:
            counts[(version_id, owner)] = counts.get((version_id, owner), 0) + 1
            positions[key] = counts[(version_id, owner)]
        numbered[pk] = comment_uuid(owner, positions[key])

    # The base row of each version per legacy base: the lowest pk of a base row whose model has that base (D-054).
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
    base_rows: dict[tuple[int, int], int] = {}
    for pk, version_id, current_id in (
        VersionElement.objects.filter(element_type_id=base_element_ct, current_id__isnull=False)
        .order_by("pk")
        .values_list("pk", "version_id", "current_id")
    ):
        legacy = base_of_model.get((version_id, model_uuid.get(current_id)))
        if legacy is not None:
            base_rows.setdefault((version_id, legacy), pk)

    links: dict[int, int] = {}
    for pk, comment_id, version_id, uuid_, _order in comment_rows:
        if comment_id not in structure:
            continue
        link = rows.get((version_id, uuid_))
        if link is None and structure[comment_id][0] == base_ct:
            link = base_rows.get((version_id, structure[comment_id][1]))
        if link is None and (element_uuid := numbered.get(pk)) is not None:
            link = rows.get((version_id, element_uuid))
        if link is not None:
            links.setdefault(comment_id, link)

    for comment_id, pk in links.items():
        Comment.objects.filter(pk=comment_id).update(element_type_id=element_ct, element_id=pk)


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_comments", "0005_add_property_model_comment_indexes"),
        ("vitrina_structure", "0055_distribution_element_uuid_backfill"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="comment",
            name="element_id",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="comment",
            name="element_type",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="element_comments",
                to="contenttypes.contenttype",
            ),
        ),
        migrations.AddIndex(
            model_name="comment",
            index=models.Index(fields=["element_type", "element_id"], name="comment_element_idx"),
        ),
        migrations.RunPython(backfill_element_link, migrations.RunPython.noop),
    ]
