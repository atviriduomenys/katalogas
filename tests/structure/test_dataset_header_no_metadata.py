"""The dataset header is written without a `Metadata` row of the dataset (spec 6.2, 6.9, task 35-1-15)."""

from __future__ import annotations

import pytest
from django.contrib.contenttypes.models import ContentType

from tests.structure.test_dataset_header import _csv, _header, _header_row
from tests.structure.test_manifest_dependencies import GROUP, _dataset, _import
from vitrina.datasets.models import Dataset
from vitrina.structure.models import Metadata


def _name(slug: str) -> str:
    return f"{GROUP}{slug}"


def _dataset_metadata_pks(dataset: Dataset) -> set[int]:
    rows = Metadata.objects.filter(content_type=ContentType.objects.get_for_model(Dataset), object_id=dataset.pk)
    return set(rows.values_list("pk", flat=True))


@pytest.mark.django_db
def test_import_writes_no_metadata_row_for_the_dataset():
    # `_dataset` gives the catalogue row that the import matches by name (D-040). The import must add no row to it.
    dataset = _dataset(_name("no-metadata-import"))
    before = _dataset_metadata_pks(dataset)

    version = _import(
        dataset,
        _csv(
            _name("no-metadata-import"), level="4", status="develop", visibility="public", eli="https://a.example/law"
        ),
    )

    assert _dataset_metadata_pks(dataset) - before == set()
    row = _header_row(version)
    header = _header(version)
    assert row.current_id is not None and row.previous_id is None
    assert row.origin_id == version.pk
    assert (header.name, header.level, header.status, header.visibility, header.eli) == (
        _name("no-metadata-import"),
        4,
        "develop",
        "public",
        "https://a.example/law",
    )
