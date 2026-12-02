"""Backfill of `DatasetDistribution.element_uuid` from its `Metadata` row (migration `vitrina_resources` 0022, D-083)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from vitrina.datasets.factories import DatasetFactory
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.models import DatasetDistribution
from vitrina.structure import VersionStatus
from tests.structure.helpers import legacy_metadata_row
from vitrina.structure.factories import VersionFactory

backfill = importlib.import_module("vitrina.resources.migrations.0022_datasetdistribution_element_uuid_backfill")


def _metadata_row(dataset, version, distribution, uuid_: str):
    return legacy_metadata_row(
        dataset=dataset,
        content_type=ContentType.objects.get_for_model(DatasetDistribution),
        object_id=distribution.pk,
        metadata_version=version,
        uuid=uuid_,
    )


@pytest.mark.django_db
def test_backfill_sets_the_element_uuid_from_the_metadata_row_of_its_version():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    distribution = DatasetDistributionFactory(dataset=dataset, metadata_version=version, element_uuid="")
    _metadata_row(dataset, version, distribution, "uuid-of-the-row")

    backfill.backfill_element_uuid(django_apps, None)

    distribution.refresh_from_db()
    assert distribution.element_uuid == "uuid-of-the-row"


@pytest.mark.django_db
def test_backfill_keeps_the_empty_element_uuid_of_a_distribution_with_no_metadata_row():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    distribution = DatasetDistributionFactory(dataset=dataset, metadata_version=version, element_uuid="")

    backfill.backfill_element_uuid(django_apps, None)

    distribution.refresh_from_db()
    assert distribution.element_uuid == ""


@pytest.mark.django_db
def test_backfill_ignores_a_metadata_row_of_another_version():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    other = VersionFactory(dataset=dataset, status=VersionStatus.PRE_RELEASE)
    distribution = DatasetDistributionFactory(dataset=dataset, metadata_version=version, element_uuid="")
    _metadata_row(dataset, other, distribution, "uuid-of-the-other")

    backfill.backfill_element_uuid(django_apps, None)

    distribution.refresh_from_db()
    assert distribution.element_uuid == ""


@pytest.mark.django_db
def test_backfill_takes_the_uuid_of_the_lowest_pk_metadata_row():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    distribution = DatasetDistributionFactory(dataset=dataset, metadata_version=version, element_uuid="")
    _metadata_row(dataset, version, distribution, "first-row")
    _metadata_row(dataset, version, distribution, "second-row")

    backfill.backfill_element_uuid(django_apps, None)

    distribution.refresh_from_db()
    assert distribution.element_uuid == "first-row"


@pytest.mark.django_db
def test_backfill_does_not_change_an_element_uuid_that_is_set():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    distribution = DatasetDistributionFactory(dataset=dataset, metadata_version=version, element_uuid="kept")
    _metadata_row(dataset, version, distribution, "uuid-of-the-row")

    backfill.backfill_element_uuid(django_apps, None)

    distribution.refresh_from_db()
    assert distribution.element_uuid == "kept"
