from django.db import migrations


def add_dependency_relation(apps, schema_editor) -> None:
    Relation = apps.get_model("vitrina_datasets", "Relation")

    relation, created = Relation.objects.get_or_create(
        name="dependency",
        defaults={"uri": "urn:example:isotc211/DS_AssociationTypeCode/dependency"},
    )
    if not created:
        return

    for language in ("lt", "en"):
        relation.set_current_language(language)
        relation.title = "Depends on"
        relation.inversive_title = "Used by"
        relation.save()


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_datasets", "0053_comment_target_verbose_names"),
    ]

    operations = [
        migrations.RunPython(add_dependency_relation, reverse_code=migrations.RunPython.noop),
    ]
