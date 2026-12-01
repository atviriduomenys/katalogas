from django.db import migrations, models
from django.db.models import OuterRef, Subquery

# Spec 6.9, decided D-036, task 35-1-13 subtask 07: a model or property request gets the uuid of its legacy row's
# `Metadata` row (the uuid is the same in every version, D-008). A request with no `Metadata` row stays null. No row is
# deleted.


def backfill_element_uuid(apps, schema_editor=None):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    RequestObject = apps.get_model("vitrina_requests", "RequestObject")

    for model_name in ("model", "property"):
        content_type = ContentType.objects.filter(app_label="vitrina_structure", model=model_name).first()
        if content_type is None:
            continue
        uuid_of_object = Metadata.objects.filter(content_type_id=content_type.pk, object_id=OuterRef("object_id"))
        RequestObject.objects.filter(content_type_id=content_type.pk).update(
            element_uuid=Subquery(uuid_of_object.order_by("pk").values("uuid")[:1])
        )


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_requests", "0010_alter_requestescalation_stopped_reason"),
        ("vitrina_structure", "0055_distribution_element_uuid_backfill"),
    ]

    operations = [
        migrations.AddField(
            model_name="requestobject",
            name="element_uuid",
            field=models.CharField(blank=True, db_index=True, max_length=255, null=True),
        ),
        migrations.RunPython(backfill_element_uuid, migrations.RunPython.noop),
    ]
