from django.db import migrations

# Spec 5.7, 6.9: each UAPI data service with children gets a root draft, reused when it has one. Each child's open root
# draft becomes a member of it. This is a separate migration because ServiceMember comes after 0025 (0028 depends on it).

UAPI_CONCEPT_CODE = "UAPI"  # vitrina.datasets.form_helpers.UAPI_CONCEPT_CODE; the migration does not import app code.


def create_service_roots(apps, schema_editor):
    Dataset = apps.get_model("vitrina_datasets", "Dataset")
    Version = apps.get_model("vitrina_structure", "Version")
    ServiceMember = apps.get_model("vitrina_structure", "ServiceMember")
    services = Dataset.objects.filter(subclass__name="service", conforms_to__code=UAPI_CONCEPT_CODE)
    for service in services:
        children = Dataset.objects.filter(
            depth=service.depth + 1, path__startswith=service.path, subclass__name="dataset"
        ).order_by("path")
        members = [
            (child, draft)
            for child in children
            if (draft := Version.objects.filter(
                dataset=child, draft=True, parent__isnull=True, discontinued__isnull=True
            ).first())
        ]
        if not members:
            continue
        root = Version.objects.filter(
            dataset=service, draft=True, parent__isnull=True, discontinued__isnull=True
        ).first() or Version.objects.create(dataset=service, status="DRAFT", draft=True, major=0, minor=0, patch=0)
        for child, draft in members:
            ServiceMember.objects.get_or_create(service_version=root, object=child, defaults={"version": draft})


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_datasets", "0048_dataset_relation_pins"),
        ("vitrina_structure", "0028_servicemember"),
    ]

    operations = [
        migrations.RunPython(create_service_roots, migrations.RunPython.noop),
    ]
