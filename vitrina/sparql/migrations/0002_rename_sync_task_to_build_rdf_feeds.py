from django.db import migrations

OLD_TASK = "vitrina.sparql.tasks.sync_public_graph"
NEW_TASK = "vitrina.sparql.tasks.build_rdf_feeds"


def rename_task(apps, schema_editor):
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    PeriodicTask.objects.filter(task=OLD_TASK).update(task=NEW_TASK, name="Build the RDF feeds")


def restore_task(apps, schema_editor):
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    PeriodicTask.objects.filter(task=NEW_TASK).update(task=OLD_TASK, name="Sync the public SPARQL graph")


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_sparql", "0001_sync_public_graph_schedule"),
    ]

    operations = [migrations.RunPython(rename_task, restore_task)]
