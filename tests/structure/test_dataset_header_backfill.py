"""Backfill of the dataset header of old versions (migration 0033, spec 6.8 Phase 3, task 26)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from tests.structure.test_dataset_header import _csv, _header, _header_row, _name, _translations
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.datasets.models import Dataset
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import DatasetHeader, Metadata, Version, VersionElement

backfill = importlib.import_module("vitrina.structure.migrations.0033_dataset_header_backfill")


def _forget_headers() -> None:
    """Makes the versions look like old ones: no header row, as before the import wrote them."""
    VersionElement.objects.filter(element_type=ContentType.objects.get_for_model(DatasetHeader)).delete()
    DatasetHeader.objects.all().delete()


def _dataset_titles(dataset: Dataset) -> dict[str, dict[str, str]]:
    rows = dataset.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


@pytest.mark.django_db
def test_backfill_gives_a_version_one_root_header_row_with_its_index_and_values():
    dataset = _dataset(_name("backfill"))
    version = _import(
        dataset,
        _csv(_name("backfill"), prefixes=2, level="4", access="public", uri="dct:x"),
    )
    imported = _header(version)
    imported_values = (imported.name, imported.uuid, imported.access, imported.level, imported.uri)
    _forget_headers()

    backfill.backfill_headers(django_apps, None)

    row = _header_row(version)
    header = row.current
    assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)
    assert row.index == 3
    assert (header.name, header.uuid, header.access, header.level, header.uri) == imported_values
    assert _translations(header) == _dataset_titles(dataset)


@pytest.mark.django_db
def test_backfill_shares_one_header_row_between_versions_with_the_same_content():
    dataset = _dataset(_name("shared"))
    version = _import(dataset, _csv(_name("shared"), access="protected"))
    second = VersionFactory(
        dataset=dataset,
        parent=version,
        draft=True,
        status=VersionStatus.DRAFT,
        major=version.major,
        minor=version.minor,
        patch=version.patch,
    )
    meta = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(Dataset), object_id=dataset.pk, metadata_version=version
    )
    meta.pk = None
    meta.metadata_version = second
    meta.save()
    _forget_headers()

    backfill.backfill_headers(django_apps, None)

    first_row, second_row = (
        VersionElement.objects.get(version=v, element_type=ContentType.objects.get_for_model(DatasetHeader))
        for v in (version, second)
    )
    assert first_row.current_id == second_row.current_id
    assert DatasetHeader.objects.filter(uuid=meta.uuid).count() == 1
    # The copy has no structure prefixes of its own, so it renders at index 1, as the manifest does.
    assert (first_row.index, second_row.index) == (2, 1)


@pytest.mark.django_db
def test_backfill_skips_a_version_without_dataset_metadata():
    dataset = _dataset(_name("no-metadata"))
    version = _import(dataset, _csv(_name("no-metadata")))
    Metadata.objects.filter(metadata_version=version).delete()
    _forget_headers()

    backfill.backfill_headers(django_apps, None)

    # The structure prefix is a row too (task 32), so only the header row is looked for.
    assert not VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader)
    ).exists()


@pytest.mark.django_db
def test_backfill_gives_no_status_when_the_status_was_not_given():
    """A dataset with no status cell has the default Status in Metadata, which is not a given value."""
    dataset = _dataset(_name("codes"))
    version = _import(dataset, _csv(_name("codes"), access="open"))
    assert _header(version).status == ""
    _forget_headers()

    backfill.backfill_headers(django_apps, None)

    assert _header(Version.objects.get(pk=version.pk)).status == ""
