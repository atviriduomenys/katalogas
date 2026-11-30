"""Name constraints of distributions and model scopes (spec 6.2, 6.9; task 35-1-02d).

The constraints are partial unique indexes on `VersionElement` (migration 0053), for the rows with `current_id` not null.
They read the copies `VersionElement.name` and `parent_uuid`, which the writers keep. The copies are checked here by the
writers, the lookups, the new draft and the migration.
"""

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, connection, transaction

from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import VersionStatus
from vitrina.structure.element_reads import distribution_element, scope_element
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import DistributionElement, ModelScopeElement, Version, VersionElement
from vitrina.structure.services import add_element, create_draft, delete_element, edit_element

MODEL = "m-1"
OTHER_MODEL = "m-2"


def _migration():
    return importlib.import_module("vitrina.structure.migrations.0053_version_element_name_constraints")


@pytest.fixture
def dataset():
    return DatasetFactory()


@pytest.fixture
def released(dataset):
    def make(major: int, minor: int = 0, patch: int = 0) -> Version:
        return VersionFactory(
            dataset=dataset,
            draft=False,
            status=VersionStatus.PRE_RELEASE,
            major=major,
            minor=minor,
            patch=patch,
        )

    return make


@pytest.fixture
def draft(dataset, released):
    """An open draft on the released version 1.0.0."""
    parent = released(1)
    return VersionFactory(
        dataset=dataset, parent=parent, draft=True, status=VersionStatus.DRAFT, major=1, minor=0, patch=0
    )


def _row(version, element, uuid, name="", parent_uuid="", current=True, previous=None):
    """A `VersionElement` written as the backfill writes it: the copies are given, nothing else is checked."""
    return VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(type(element)),
        uuid=uuid,
        current_id=element.pk if current else None,
        previous_id=previous.pk if previous is not None else None,
        origin=version,
        name=name,
        parent_uuid=parent_uuid,
    )


def _dist(version, uuid, name):
    return add_element(version, DistributionElement, {"name": name}, element_uuid=uuid)


def _scope(version, uuid, name, model_uuid=MODEL):
    return add_element(version, ModelScopeElement, {"name": name, "model_uuid": model_uuid}, element_uuid=uuid)


# Distributions: unique by name in a version (spec 6.2)


@pytest.mark.django_db
def test_two_distributions_with_one_name_in_one_version_are_refused(draft):
    _dist(draft, "d-1", "data.csv")
    with transaction.atomic(), pytest.raises(IntegrityError):
        _dist(draft, "d-2", "data.csv")


@pytest.mark.django_db
def test_the_same_distribution_name_is_allowed_in_another_version(released, draft):
    other = released(2)
    _row(other, DistributionElement.objects.create(name="data.csv"), "d-0", name="data.csv")
    _dist(draft, "d-1", "data.csv")
    assert VersionElement.objects.filter(version=other, name="data.csv").exists()
    assert VersionElement.objects.filter(version=draft, name="data.csv").exists()


@pytest.mark.django_db
def test_the_same_distribution_name_is_allowed_after_the_first_row_is_deleted(draft):
    parent = draft.parent
    _row(parent, DistributionElement.objects.create(name="data.csv"), "d-0", name="data.csv")
    element = VersionElement.objects.get(version=parent, uuid="d-0").current
    _row(draft, element, "d-0", name="data.csv", previous=element)
    delete_element(draft, "d-0")
    _dist(draft, "d-1", "data.csv")
    assert VersionElement.objects.filter(version=draft, current_id__isnull=False, name="data.csv").count() == 1


# Scopes: unique by name in a model (spec 6.2, 6.9)


@pytest.mark.django_db
def test_two_scopes_with_one_name_are_refused_in_one_model(draft):
    _scope(draft, "s-1", "main")
    with transaction.atomic(), pytest.raises(IntegrityError):
        _scope(draft, "s-2", "main")


@pytest.mark.django_db
def test_the_same_scope_name_is_allowed_in_two_models(draft):
    _scope(draft, "s-1", "main", model_uuid=MODEL)
    _scope(draft, "s-2", "main", model_uuid=OTHER_MODEL)
    assert VersionElement.objects.filter(version=draft, name="main").count() == 2


@pytest.mark.django_db
def test_a_renamed_scope_cannot_take_a_name_of_its_model(draft):
    _scope(draft, "s-1", "main")
    _scope(draft, "s-2", "other")
    with transaction.atomic(), pytest.raises(IntegrityError):
        edit_element(draft, "s-2", {"name": "main"})


# The copies are kept by the writers (spec 6.2)


@pytest.mark.django_db
def test_add_element_sets_the_name_and_the_parent_copies(draft):
    _scope(draft, "s-1", "main", model_uuid=MODEL)
    _dist(draft, "d-1", "data.csv")
    assert VersionElement.objects.get(version=draft, uuid="s-1").name == "main"
    assert VersionElement.objects.get(version=draft, uuid="s-1").parent_uuid == MODEL
    assert VersionElement.objects.get(version=draft, uuid="d-1").name == "data.csv"
    assert VersionElement.objects.get(version=draft, uuid="d-1").parent_uuid == ""


@pytest.mark.django_db
def test_a_name_change_updates_the_name_copy(draft):
    _scope(draft, "s-1", "main")
    edit_element(draft, "s-1", {"name": "renamed"})
    assert VersionElement.objects.get(version=draft, uuid="s-1").name == "renamed"


@pytest.mark.django_db
def test_a_parent_change_updates_the_parent_copy(draft):
    _scope(draft, "s-1", "main", model_uuid=MODEL)
    edit_element(draft, "s-1", {"model_uuid": OTHER_MODEL})
    assert VersionElement.objects.get(version=draft, uuid="s-1").parent_uuid == OTHER_MODEL


@pytest.mark.django_db
def test_later_writes_keep_the_copies(draft):
    _scope(draft, "s-1", "main", model_uuid=MODEL)
    edit_element(draft, "s-1", {"name": "renamed"})
    edit_element(draft, "s-1", {"ref": "other ref"})
    row = VersionElement.objects.get(version=draft, uuid="s-1")
    assert (row.name, row.parent_uuid) == ("renamed", MODEL)


@pytest.mark.django_db
def test_a_name_change_of_a_shared_variation_updates_the_copy(draft):
    parent = draft.parent
    element = DistributionElement.objects.create(name="data.csv")
    _row(parent, element, "d-1", name="data.csv")
    _row(draft, element, "d-1", name="data.csv", previous=element)
    edit_element(draft, "d-1", {"name": "new.csv"})
    assert VersionElement.objects.get(version=draft, uuid="d-1").name == "new.csv"
    assert VersionElement.objects.get(version=parent, uuid="d-1").name == "data.csv"


@pytest.mark.django_db
def test_a_new_draft_copies_the_copies(dataset, released):
    parent = released(1)
    element = DistributionElement.objects.create(name="data.csv")
    _row(parent, element, "d-1", name="data.csv")
    scope = ModelScopeElement.objects.create(name="main", model_uuid=MODEL)
    _row(parent, scope, "s-1", name="main", parent_uuid=MODEL)

    draft = create_draft(dataset, parent=parent)

    assert VersionElement.objects.get(version=draft, uuid="d-1").name == "data.csv"
    copy = VersionElement.objects.get(version=draft, uuid="s-1")
    assert (copy.name, copy.parent_uuid) == ("main", MODEL)


# The lookups read the copies (spec 6.9)


@pytest.mark.django_db
def test_distribution_lookup_reads_the_name_copy(draft):
    element = DistributionElement.objects.create(name="element name")
    _row(draft, element, "d-1", name="data.csv")
    assert distribution_element(draft, "data.csv") == element
    assert distribution_element(draft, "element name") is None


@pytest.mark.django_db
def test_scope_lookup_reads_the_name_and_parent_copies(draft):
    scope = ModelScopeElement.objects.create(name="other", model_uuid=OTHER_MODEL)
    _row(draft, scope, "s-1", name="main", parent_uuid=MODEL)
    assert scope_element(draft, MODEL, "main") == scope
    assert scope_element(draft, OTHER_MODEL, "main") is None


# The migration (spec 6.2): backfill, the data check, then the partial indexes


@pytest.mark.django_db
def test_backfill_copies_the_name_and_the_parent_of_the_current_rows(draft):
    element = DistributionElement.objects.create(name="data.csv")
    scope = ModelScopeElement.objects.create(name="main", model_uuid=MODEL)
    _row(draft, element, "d-1")
    _row(draft, scope, "s-1")
    _row(draft, scope, "s-2", current=False, previous=scope)

    _migration().copy_names(django_apps)

    assert VersionElement.objects.get(version=draft, uuid="d-1").name == "data.csv"
    copy = VersionElement.objects.get(version=draft, uuid="s-1")
    assert (copy.name, copy.parent_uuid) == ("main", MODEL)
    assert VersionElement.objects.get(version=draft, uuid="s-2").name == ""


@pytest.fixture
def without_name_indexes():
    """The partial indexes are removed for the test transaction, so duplicates can be written for the data check."""
    with connection.cursor() as cursor:
        cursor.execute("DROP INDEX IF EXISTS version_element_dist_name_uniq")
        cursor.execute("DROP INDEX IF EXISTS version_element_scope_name_uniq")


@pytest.mark.django_db
def test_the_data_check_stops_on_two_distributions_with_one_name(without_name_indexes, draft):
    _row(draft, DistributionElement.objects.create(name="data.csv"), "d-1", name="data.csv")
    _row(draft, DistributionElement.objects.create(name="data.csv"), "d-2", name="data.csv")
    with pytest.raises(RuntimeError, match="data.csv"):
        _migration().check_name_duplicates(django_apps)


@pytest.mark.django_db
def test_the_data_check_stops_on_two_scopes_with_one_name_in_a_model(without_name_indexes, draft):
    _row(draft, ModelScopeElement.objects.create(name="main", model_uuid=MODEL), "s-1", name="main", parent_uuid=MODEL)
    _row(draft, ModelScopeElement.objects.create(name="main", model_uuid=MODEL), "s-2", name="main", parent_uuid=MODEL)
    with pytest.raises(RuntimeError, match="main"):
        _migration().check_name_duplicates(django_apps)


@pytest.mark.django_db
def test_the_data_check_passes_when_names_differ_and_rows_are_deleted(without_name_indexes, draft):
    _row(draft, DistributionElement.objects.create(name="data.csv"), "d-1", name="data.csv")
    deleted = DistributionElement.objects.create(name="data.csv")
    _row(draft, deleted, "d-2", name="data.csv", current=False, previous=deleted)
    _row(draft, ModelScopeElement.objects.create(name="main", model_uuid=MODEL), "s-1", name="main", parent_uuid=MODEL)
    _row(
        draft,
        ModelScopeElement.objects.create(name="main", model_uuid=OTHER_MODEL),
        "s-2",
        name="main",
        parent_uuid=OTHER_MODEL,
    )
    _migration().check_name_duplicates(django_apps)
