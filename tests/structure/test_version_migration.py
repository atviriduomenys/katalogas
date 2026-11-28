import importlib

import pytest
from django.apps import apps as django_apps
from django.db import connection
from django.utils import timezone

from vitrina.classifiers.factories import ConceptFactory
from vitrina.datasets.factories import DatasetFactory, DCATResourceSubclassFactory
from vitrina.datasets.form_helpers import UAPI_CONCEPT_CODE
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.structure import VersionStatus
from vitrina.structure.models import ServiceMember, Version

backfill = importlib.import_module("vitrina.structure.migrations.0025_version_draft_backfill")
service_roots = importlib.import_module("vitrina.structure.migrations.0029_service_root_drafts")


@pytest.fixture
def old_drafts():
    """Old data was written before `version_one_root_draft` (0026), so the test drops it for its own transaction."""
    constraint = next(c for c in Version._meta.constraints if c.name == "version_one_root_draft")
    with connection.schema_editor() as editor:
        editor.remove_constraint(Version, constraint)


def _number(version: Version) -> tuple[int, int, int]:
    return version.major, version.minor, version.patch


def _old_draft(dataset, number: int) -> Version:
    return Version.objects.create(dataset=dataset, status=VersionStatus.DRAFT, draft=True, version=number)


def _uapi_service() -> Dataset:
    return Dataset.objects.get(
        pk=DatasetFactory(
            subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.SERVICE),
            conforms_to=ConceptFactory(code=UAPI_CONCEPT_CODE),
        ).pk
    )


def _child(parent: Dataset) -> Dataset:
    child = DatasetFactory(subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.DATASET))
    child.move(Dataset.objects.get(pk=parent.pk), "sorted-child")
    return Dataset.objects.get(pk=child.pk)


@pytest.mark.django_db
def test_a_resource_with_one_draft_becomes_a_root_draft(old_drafts):
    dataset = DatasetFactory()
    Version.objects.filter(dataset=dataset).update(version=1, major=2, minor=3, patch=4)

    backfill.backfill_drafts(django_apps, None)

    root = Version.objects.get(dataset=dataset)
    assert _number(root) == (0, 0, 0)
    assert root.draft and root.parent_id is None and root.discontinued is None
    assert root.status == VersionStatus.DRAFT


@pytest.mark.django_db
def test_only_the_highest_numbered_draft_is_kept_and_the_others_are_discontinued(old_drafts):
    dataset = DatasetFactory()
    first = Version.objects.get(dataset=dataset)
    Version.objects.filter(pk=first.pk).update(version=1)
    second = _old_draft(dataset, 2)
    third = _old_draft(dataset, 3)

    backfill.backfill_drafts(django_apps, None)

    kept = Version.objects.get(pk=third.pk)
    assert _number(kept) == (0, 0, 0)
    assert kept.draft and kept.parent_id is None and kept.discontinued is None
    today = timezone.now().date()
    for pk, patch in ((first.pk, 1), (second.pk, 2)):
        old = Version.objects.get(pk=pk)
        assert _number(old) == (-1, 0, patch)
        assert old.draft and old.parent_id is None and old.base_id is None
        assert old.discontinued == today
        assert old.status == VersionStatus.DRAFT


@pytest.mark.django_db
def test_a_uapi_service_with_children_gets_a_root_draft_with_its_children_as_members(old_drafts):
    service = _uapi_service()
    child = _child(service)
    child_draft = Version.objects.get(dataset=child, draft=True, parent=None)
    Version.objects.filter(dataset=service).delete()
    lonely = _uapi_service()
    Version.objects.filter(dataset=lonely).delete()

    service_roots.create_service_roots(django_apps, None)

    root = Version.objects.get(dataset=service, draft=True, parent=None, discontinued=None)
    assert root.status == VersionStatus.DRAFT
    assert list(ServiceMember.objects.filter(service_version=root).values_list("object_id", "version_id")) == [
        (child.pk, child_draft.pk)
    ]
    assert not Version.objects.filter(dataset=lonely).exists()


@pytest.mark.django_db
def test_the_migration_stops_when_a_version_is_not_a_draft(old_drafts):
    dataset = DatasetFactory()
    Version.objects.filter(dataset=dataset).update(status=VersionStatus.PRE_RELEASE)
    _old_draft(dataset, 2)

    with pytest.raises(RuntimeError, match="status other than DRAFT"):
        backfill.backfill_drafts(django_apps, None)

    assert not Version.objects.filter(discontinued__isnull=False).exists()
