from django.db import migrations


def add_aprof_subclass(apps, schema_editor) -> None:
    DCATResourceSubclass = apps.get_model("vitrina_datasets", "DCATResourceSubclass")

    subclass, _ = DCATResourceSubclass.objects.get_or_create(
        name="aprof",
        defaults={"uri": "dcat:Dataset"},
    )

    subclass.set_current_language("lt")
    subclass.title = "Taikomasis profilis"
    subclass.description = (
        "Išorinis taikomasis profilis: žodyno ar standarto taikymo taisyklių rinkinys (SHACL, OWL/RDFS, SKOS)."
    )
    subclass.save()

    subclass.set_current_language("en")
    subclass.title = "Application profile"
    subclass.description = "An external application profile: a set of rules (SHACL, OWL/RDFS, SKOS) for applying a vocabulary or a standard."
    subclass.save()


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_datasets", "0051_dataset_average_level"),
    ]

    operations = [
        migrations.RunPython(add_aprof_subclass, reverse_code=migrations.RunPython.noop),
    ]
