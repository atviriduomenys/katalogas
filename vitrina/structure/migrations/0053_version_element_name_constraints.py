from django.db import migrations, models
from django.db.models import Count, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce

# Spec 6.2, task 35-1-02d: the name copies of `VersionElement` and the name constraints of distributions and scopes.
# The partial unique indexes need the content type ids, so they are added here, after the copies are backfilled and
# checked. The model's Meta does not hold them (see `VersionElement`).

DISTRIBUTION_INDEX = "version_element_dist_name_uniq"
SCOPE_INDEX = "version_element_scope_name_uniq"


def _content_type_id(apps, model: str) -> int:
    ContentType = apps.get_model("contenttypes", "ContentType")
    return ContentType.objects.get_or_create(app_label="vitrina_structure", model=model)[0].pk


def copy_names(apps, schema_editor=None):
    """Sets `name` of every current row from its element, and `parent_uuid` of a scope from its `model_uuid`.

    A deleted row (`current_id` null) has no element to copy from, so it keeps "".
    """
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    ModelScopeElement = apps.get_model("vitrina_structure", "ModelScopeElement")
    ContentType = apps.get_model("contenttypes", "ContentType")

    for type_id in VersionElement.objects.values_list("element_type_id", flat=True).distinct():
        content_type = ContentType.objects.get(pk=type_id)
        element = apps.get_model(content_type.app_label, content_type.model)
        rows = VersionElement.objects.filter(element_type_id=type_id, current_id__isnull=False)
        rows.update(
            name=Coalesce(Subquery(element.objects.filter(pk=OuterRef("current_id")).values("name")[:1]), Value(""))
        )

    scopes = VersionElement.objects.filter(
        element_type_id=_content_type_id(apps, "modelscopeelement"), current_id__isnull=False
    )
    scopes.update(
        parent_uuid=Coalesce(
            Subquery(ModelScopeElement.objects.filter(pk=OuterRef("current_id")).values("model_uuid")[:1]),
            Value(""),
        )
    )


def check_name_duplicates(apps, schema_editor=None):
    """Stops the migration when a version has two distributions with one name, or a model two scopes with one name.

    Checked on the current rows only, as the constraints are (spec 6.2).
    """
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    current = VersionElement.objects.filter(current_id__isnull=False)

    problems = []
    distributions = current.filter(element_type_id=_content_type_id(apps, "distributionelement"))
    for row in distributions.values("version_id", "name").annotate(n=Count("id")).filter(n__gt=1):
        problems.append(f"version {row['version_id']} has {row['n']} distributions named {row['name']!r}")
    scopes = current.filter(element_type_id=_content_type_id(apps, "modelscopeelement"))
    for row in scopes.values("version_id", "parent_uuid", "name").annotate(n=Count("id")).filter(n__gt=1):
        problems.append(
            f"version {row['version_id']}, model {row['parent_uuid']!r} has {row['n']} scopes named {row['name']!r}"
        )
    if problems:
        raise RuntimeError(
            "Name constraints cannot be added, fix these duplicates first: " + "; ".join(sorted(problems))
        )


def _name_constraints(apps):
    VersionElement = apps.get_model("vitrina_structure", "VersionElement")
    distribution = models.UniqueConstraint(
        fields=["version", "element_type", "name"],
        condition=Q(current_id__isnull=False, element_type_id=_content_type_id(apps, "distributionelement")),
        name=DISTRIBUTION_INDEX,
    )
    scope = models.UniqueConstraint(
        fields=["version", "element_type", "parent_uuid", "name"],
        condition=Q(current_id__isnull=False, element_type_id=_content_type_id(apps, "modelscopeelement")),
        name=SCOPE_INDEX,
    )
    return VersionElement, [distribution, scope]


def add_name_constraints(apps, schema_editor):
    model, constraints = _name_constraints(apps)
    for constraint in constraints:
        schema_editor.add_constraint(model, constraint)


def remove_name_constraints(apps, schema_editor):
    model, constraints = _name_constraints(apps)
    for constraint in constraints:
        schema_editor.remove_constraint(model, constraint)


def add_names_and_constraints(apps, schema_editor):
    copy_names(apps, schema_editor)
    check_name_duplicates(apps, schema_editor)
    add_name_constraints(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("vitrina_structure", "0052_manifest_import_errors"),
    ]

    operations = [
        migrations.AddField(
            model_name="versionelement",
            name="name",
            field=models.CharField(blank=True, default="", max_length=400, verbose_name="Vardas"),
        ),
        migrations.AddField(
            model_name="versionelement",
            name="parent_uuid",
            field=models.CharField(blank=True, default="", max_length=255, verbose_name="Elemento id"),
        ),
        migrations.RunPython(add_names_and_constraints, remove_name_constraints),
    ]
