"""The maturity is the `Dataset.average_level` column (D-081, spec 6.9): `update_level` writes it, `get_level` reads it, and no
catalogue `Metadata` row is read or written for it.
"""

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from tests.structure.helpers import add_model_element
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.structure.factories import MetadataFactory, VersionFactory
from vitrina.structure.models import Metadata, Model

pytestmark = pytest.mark.django_db
BACKFILL = "vitrina.datasets.migrations.0051_dataset_average_level"


def _column(dataset: Dataset) -> int | None:
    return Dataset.objects.values_list("average_level", flat=True).get(pk=dataset.pk)


def _catalogue_rows(dataset: Dataset):
    return Metadata.objects.filter(content_type=ContentType.objects.get_for_model(Dataset), object_id=dataset.pk)


def test_update_level_writes_the_column_and_no_catalogue_row():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    add_model_element(version, "datasets/x/Three", level_given=3)
    add_model_element(version, "datasets/x/Five", level_given=5)

    dataset.update_level()

    assert _column(dataset) == 4
    assert not _catalogue_rows(dataset).exclude(average_level=None).exists()


def test_update_level_with_no_levels_writes_nothing():
    dataset = DatasetFactory()
    VersionFactory(dataset=dataset)
    Dataset.objects.filter(pk=dataset.pk).update(average_level=2)

    dataset.update_level()

    assert _column(dataset) == 2


def test_get_level_returns_the_column_and_reads_no_catalogue_row():
    dataset = DatasetFactory()
    Dataset.objects.filter(pk=dataset.pk).update(average_level=3)
    _catalogue_rows(dataset).update(average_level=9)

    assert Dataset.objects.get(pk=dataset.pk).get_level() == 3


def test_get_level_is_none_when_the_column_is_empty():
    dataset = DatasetFactory()
    _catalogue_rows(dataset).update(average_level=9)

    assert Dataset.objects.get(pk=dataset.pk).get_level() is None


def test_backfill_copies_the_first_catalogue_row_average_of_each_dataset():
    named = DatasetFactory()
    other = DatasetFactory()
    # A model row of the dataset's pk, older than its catalogue rows, must not be the maturity.
    MetadataFactory(content_type=ContentType.objects.get_for_model(Model), object_id=named.pk, average_level=9)
    MetadataFactory(
        dataset=named, content_type=ContentType.objects.get_for_model(Dataset), object_id=named.pk, average_level=3
    )
    MetadataFactory(
        dataset=named, content_type=ContentType.objects.get_for_model(Dataset), object_id=named.pk, average_level=5
    )
    MetadataFactory(
        dataset=other, content_type=ContentType.objects.get_for_model(Dataset), object_id=other.pk, average_level=2
    )
    Dataset.objects.filter(pk__in=[named.pk, other.pk]).update(average_level=None)

    importlib.import_module(BACKFILL).fill_dataset_average_level(django_apps, None)

    assert _column(named) == 3
    assert _column(other) == 2


def test_backfill_leaves_a_dataset_with_no_catalogue_row_empty():
    dataset = DatasetFactory()
    _catalogue_rows(dataset).delete()
    Dataset.objects.filter(pk=dataset.pk).update(average_level=4)

    importlib.import_module(BACKFILL).fill_dataset_average_level(django_apps, None)

    assert _column(dataset) is None
