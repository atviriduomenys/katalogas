"""The model and field counts of the statistics come from the element rows of the current version (task 35-1-09, unit 02,
D-037). The date is the origin of the element row (`origin.created`), and the stored counts are reset on each run.
"""

from datetime import datetime, timezone
from unittest.mock import Mock, patch

import pytest
from django.db.models import Sum

from vitrina.datasets.factories import DatasetFactory
from vitrina.statistics.models import DatasetStats
from vitrina.statistics.services import build_dataset_stats
from vitrina.structure import VersionStatus
from vitrina.structure.factories import ModelFactory, PropertyFactory, VersionFactory
from vitrina.structure.models import PropertyElement, Version
from tests.structure.helpers import add_element_row, add_model_element

DAY_1 = datetime(2023, 5, 10, 10, 0, 0, tzinfo=timezone.utc)
DAY_2 = datetime(2023, 6, 1, 10, 0, 0, tzinfo=timezone.utc)


def _version_on(dataset, day, **kwargs):
    version = VersionFactory(dataset=dataset, **kwargs)
    Version.objects.filter(pk=version.pk).update(created=day)
    return version


def _sum(dataset, field: str) -> int:
    return DatasetStats.objects.filter(dataset_id=dataset.pk).aggregate(total=Sum(field))["total"] or 0


def _counts_on(dataset, field: str, day) -> int:
    row = DatasetStats.objects.filter(dataset_id=dataset.pk, created=day.date()).first()
    return (getattr(row, field) or 0) if row else 0


@pytest.fixture
def no_spinta():
    with patch("vitrina.statistics.services.requests.get", return_value=Mock(content=b"{}")):
        yield


@pytest.mark.django_db
def test_a_model_element_is_counted_on_the_day_its_origin_was_created(no_spinta):
    dataset = DatasetFactory()
    version = _version_on(dataset, DAY_1)
    add_model_element(version, "x/Person", "m-1")

    build_dataset_stats()

    assert _counts_on(dataset, "model_count", DAY_1) == 1


@pytest.mark.django_db
def test_a_legacy_model_row_without_an_element_row_is_not_counted(no_spinta):
    dataset = DatasetFactory()
    version = _version_on(dataset, DAY_1)
    ModelFactory(dataset=dataset, metadata_version=version)

    build_dataset_stats()

    assert _sum(dataset, "model_count") == 0


@pytest.mark.django_db
def test_a_model_moved_to_a_later_version_is_counted_once_on_the_later_day(no_spinta):
    dataset = DatasetFactory()
    released = _version_on(dataset, DAY_1, draft=False, status=VersionStatus.STABLE, major=1, version=10)
    add_model_element(released, "x/Person", "m-1")
    build_dataset_stats()
    assert _counts_on(dataset, "model_count", DAY_1) == 1

    later = _version_on(dataset, DAY_2, draft=True, status=VersionStatus.DRAFT, parent=released, major=2, version=11)
    add_model_element(later, "x/Person", "m-2")
    build_dataset_stats()

    assert _counts_on(dataset, "model_count", DAY_1) == 0
    assert _counts_on(dataset, "model_count", DAY_2) == 1
    assert _sum(dataset, "model_count") == 1


@pytest.mark.django_db
def test_a_model_of_an_older_version_only_is_not_counted(no_spinta):
    dataset = DatasetFactory()
    released = _version_on(dataset, DAY_1, draft=False, status=VersionStatus.STABLE, major=1, version=10)
    add_model_element(released, "x/Person", "m-1")
    _version_on(dataset, DAY_2, draft=True, status=VersionStatus.DRAFT, parent=released, major=2, version=11)

    build_dataset_stats()

    assert _sum(dataset, "model_count") == 0


@pytest.mark.django_db
def test_a_property_element_is_a_field_on_the_day_its_origin_was_created(no_spinta):
    dataset = DatasetFactory()
    version = _version_on(dataset, DAY_1)
    add_model_element(version, "x/Person", "m-1")
    prop = PropertyElement.objects.create(uuid="p-1", name="id", model_uuid="m-1")
    add_element_row(version, prop, "p-1", "id", parent_uuid="m-1")

    build_dataset_stats()

    assert _counts_on(dataset, "field_count", DAY_1) == 1


@pytest.mark.django_db
def test_a_legacy_property_without_an_element_row_is_not_a_field(no_spinta):
    dataset = DatasetFactory()
    version = _version_on(dataset, DAY_1)
    model = ModelFactory(dataset=dataset, metadata_version=version)
    PropertyFactory(model=model, metadata_version=version, given=False)

    build_dataset_stats()

    assert _sum(dataset, "field_count") == 0
