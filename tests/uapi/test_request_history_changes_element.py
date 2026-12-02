"""`RequestHistoryChanges.element` points to `VersionElement`, nullable: backfill, writes and the three migrations
(spec 6.2, 6.8 Phase 3, 6.9; task 35-1-14)."""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Metadata, Prefix, VersionElement
from vitrina.uapi import ChangedBy, ChangeType
from vitrina.uapi.factories import RequestHistoryFactory
from vitrina.uapi.models import RequestHistoryChanges

STATE_0011 = [("vitrina_uapi", "0011_requesthistorychanges_version_element")]
STATE_0013 = [("vitrina_uapi", "0013_requesthistorychanges_element_switch")]


@pytest.fixture
def latest_schema():
    """Puts the schema back to the latest migration, also when the test fails in the middle."""
    yield
    _migrate(STATE_0013)


def _migrate(targets):
    """Migrates to `targets` and returns the historical apps of that state."""
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return MigrationExecutor(connection).loader.project_state(targets).apps


def _metadata(dataset, version, uuid: str) -> Metadata:
    """The legacy `Metadata` row the 0011 to 0012 migrations read (migration input, so no element factory)."""
    return Metadata.objects.create(
        dataset=dataset,
        metadata_version=version,
        uuid=uuid,
        content_type=ContentType.objects.get_for_model(Dataset),
        object_id=dataset.pk,
        version=1,
    )


def _element(version, uuid: str) -> VersionElement:
    return VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(Prefix),
        uuid=uuid,
        origin=version,
    )


@pytest.mark.django_db(transaction=True)
def test_backfill_points_each_old_row_to_the_version_element_of_its_metadata(latest_schema):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    other_version = VersionFactory(
        dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0
    )
    matched = _metadata(dataset, version, "u-1")
    unmatched = _metadata(dataset, version, "u-2")
    other_version_only = _metadata(dataset, version, "u-3")
    element = _element(version, "u-1")
    _element(other_version, "u-3")
    history = RequestHistoryFactory()

    apps = _migrate(STATE_0011)
    Change = apps.get_model("vitrina_uapi", "RequestHistoryChanges")
    rows = {
        name: Change.objects.create(
            request_history_id=history.pk, element_id=meta.pk, changed_by=ChangedBy.ADMIN, change_type=ChangeType.CREATE
        ).pk
        for name, meta in {"matched": matched, "unmatched": unmatched, "other": other_version_only}.items()
    }

    apps = _migrate([("vitrina_uapi", "0012_requesthistorychanges_element_backfill")])
    Change = apps.get_model("vitrina_uapi", "RequestHistoryChanges")
    linked = dict(Change.objects.values_list("pk", "version_element_id"))

    assert linked[rows["matched"]] == element.pk
    assert linked[rows["unmatched"]] is None
    assert linked[rows["other"]] is None
    assert Change.objects.count() == 3


@pytest.mark.django_db(transaction=True)
def test_switch_reverses_to_the_metadata_link_where_a_row_matches(latest_schema):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    meta = _metadata(dataset, version, "r-1")
    element = _element(version, "r-1")
    history = RequestHistoryFactory()
    RequestHistoryChanges.objects.create(
        request_history=history, element=element, changed_by=ChangedBy.ADMIN, change_type=ChangeType.CREATE
    )

    apps = _migrate(STATE_0011)
    Change = apps.get_model("vitrina_uapi", "RequestHistoryChanges")

    assert list(Change.objects.values_list("element_id", flat=True)) == [meta.pk]

    _migrate([("vitrina_uapi", "0010_alter_agentenvironment_uri")])


@pytest.mark.django_db
def test_a_change_points_to_a_version_element_and_writes_no_metadata():
    version = VersionFactory()
    element = _element(version, "w-1")
    history = RequestHistoryFactory()
    metadata_before = Metadata.objects.count()

    change = RequestHistoryChanges.objects.create(
        request_history=history, element=element, changed_by=ChangedBy.ADMIN, change_type=ChangeType.CREATE
    )

    change.refresh_from_db()
    assert change.element == element
    assert change.element_id == element.pk
    assert Metadata.objects.count() == metadata_before
    relations = {f.related_model for f in RequestHistoryChanges._meta.concrete_fields if f.is_relation}
    assert Metadata not in relations
    assert VersionElement in relations


@pytest.mark.django_db
def test_element_is_nullable():
    history = RequestHistoryFactory()

    change = RequestHistoryChanges.objects.create(
        request_history=history, element=None, changed_by=ChangedBy.AGENT, change_type=ChangeType.CREATE
    )

    assert RequestHistoryChanges.objects.get(pk=change.pk).element_id is None
