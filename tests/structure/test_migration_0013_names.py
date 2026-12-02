"""Migration 0013 names the datasets it adds Metadata rows for by the rule of its own time (#2866)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from tests.structure.helpers import legacy_metadata_row
from tests.structure.test_manifest_dependencies import _dataset
from vitrina.datasets.helpers import generate_dataset_name
from vitrina.datasets.models import Dataset

fix = importlib.import_module("vitrina.structure.migrations.0013_dataset_datasetdistribution_data_fix")


@pytest.mark.django_db
def test_name_skips_a_base_name_already_taken_by_a_metadata_row():
    dataset = _dataset("catalogue/0013-new")
    base = generate_dataset_name(dataset.organization, dataset.title)
    other = _dataset("catalogue/0013-other")
    legacy_metadata_row(
        dataset=other,
        content_type=ContentType.objects.get_for_model(Dataset),
        object_id=other.pk,
        name=base,
    )

    assert fix.generate_unique_dataset_name(django_apps, dataset.organization, dataset) == f"{base}_1"


@pytest.mark.django_db
def test_name_is_the_base_name_when_no_metadata_row_takes_it():
    dataset = _dataset("catalogue/0013-free")
    base = generate_dataset_name(dataset.organization, dataset.title)

    assert fix.generate_unique_dataset_name(django_apps, dataset.organization, dataset) == base
