import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

# Spec 6.2, 6.8 Phase 3, D-052, task 35-1-13 subtask 02: a STRUCTURE comment is linked to the `VersionElement` row of its
# own version and uuid, the row of its `Metadata` row (`metadata_version`, `uuid`), whatever its `current`. A comment with
# no such row stays null. No row is deleted.


def backfill_element_link(apps, schema_editor=None):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Comment = apps.get_model("vitrina_comments", "Comment")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")

    comment_ct = ContentType.objects.get_or_create(app_label="vitrina_comments", model="comment")[0].pk
    structure_comment_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="structurecomment")[
        0
    ].pk
    element_ct = ContentType.objects.get_or_create(app_label="vitrina_structure", model="versionelement")[0].pk

    # The element row of each (version, uuid) of a structure comment.
    rows: dict[tuple[int, str], int] = {}
    for pk, version_id, uuid_ in VersionElement.objects.filter(element_type_id=structure_comment_ct).values_list(
        "pk", "version_id", "uuid"
    ):
        rows.setdefault((version_id, uuid_), pk)

    structure_comments = set(Comment.objects.filter(type="STRUCTURE").values_list("pk", flat=True))
    links: dict[int, int] = {}
    for comment_id, version_id, uuid_ in (
        Metadata.objects.filter(content_type_id=comment_ct, metadata_version__isnull=False)
        .order_by("pk")
        .values_list("object_id", "metadata_version_id", "uuid")
    ):
        if comment_id in structure_comments and (pk := rows.get((version_id, uuid_))) is not None:
            links.setdefault(comment_id, pk)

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
