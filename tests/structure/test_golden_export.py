"""
Golden tests for the CSV export (`datasets_to_tabular`).

Each valid fixture CSV in `golden/` is imported, exported, and compared byte for byte with
`golden/<name>.export.csv`. Set `UPDATE_GOLDEN=1` to rewrite the golden files, and review the diff.

Invalid fixtures (`invalid_*.csv`) must be reported as structure import errors.
"""

import csv
import io
import os
import random
import uuid
from pathlib import Path

import pytest
from factory.django import FileField
from faker import Faker

from vitrina.cms.factories import FilerFileFactory
from vitrina.comments.models import Comment
from vitrina.datasets.factories import DatasetFactory, DatasetStructureFactory
from vitrina.orgs.factories import OrganizationFactory
from vitrina.resources.factories import DatasetDistributionFactory, FileFormat
from vitrina.structure.models import DatasetHeader, Metadata, Version
from vitrina.structure.services import DATASET, add_element, create_structure_objects, datasets_to_tabular

GOLDEN_DIR = Path(__file__).parent / "golden"
GOLDEN_WHITELIST = ["datasets/gov/golden/"]


@pytest.fixture(autouse=True)
def _seeded_uuids(monkeypatch):
    """Imported rows without an id get a uuid4; seed it so exported ids are byte-stable.

    The open root draft is made by DatasetFactory, whose metadata id is a Faker uuid, so Faker is seeded too.
    """
    rng = random.Random(0)
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=rng.getrandbits(128), version=4))
    Faker.seed(0)


def _read_fixture(name: str) -> str:
    return (GOLDEN_DIR / f"{name}.csv").read_text(encoding="utf-8")


def _create_structure(name: str, dataset_name: str, title: str, description: str, version=None):
    """Import a fixture CSV as a dataset structure. Returns the structure and its version."""
    organization = OrganizationFactory(whitelisted_names=GOLDEN_WHITELIST)
    # The file is made first: the seeded uuids of the fixtures follow this order.
    file = FilerFileFactory(file=FileField(filename=f"{name}.csv", data=_read_fixture(name)))
    dataset = DatasetFactory(organization=organization, metadata=dataset_name, title=title, description=description)
    # The factory's header row has no element row. Give it one, as the import of a version has (spec 6.2, D-018).
    header = Metadata.objects.get(dataset=dataset)
    add_element(header.metadata_version, DatasetHeader, {"name": header.name}, element_uuid=header.uuid)
    structure = DatasetStructureFactory(file=file, dataset=dataset)
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure, version)
    return structure, version


def _import(name: str, dataset_name: str, title: str, description: str, version=None):
    """Import a valid fixture CSV as a dataset. Returns the dataset and its version."""
    structure, version = _create_structure(name, dataset_name, title, description, version)
    assert _structure_errors() == []
    return structure.dataset, version


def _structure_errors() -> list[str]:
    return list(Comment.objects.filter(type=Comment.STRUCTURE_ERROR).values_list("body", flat=True))


def _export(dataset, version) -> str:
    """The table render, which is the oracle for the Manifest (6.8). It is not the export of the app."""
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=DATASET)
    writer.writeheader()
    for row in datasets_to_tabular(dataset, version=version):
        writer.writerow({column: row[column] for column in DATASET})
    return stream.getvalue()


def _assert_golden(actual: str, name: str) -> None:
    path = GOLDEN_DIR / f"{name}.export.csv"
    if os.environ.get("UPDATE_GOLDEN") == "1":
        path.write_bytes(actual.encode("utf-8"))
    expected = path.read_bytes().decode("utf-8")
    assert actual == expected


@pytest.mark.django_db
def test_golden_export__models_properties_enums():
    dataset, version = _import("models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description")
    _assert_golden(_export(dataset, version), "models_properties_enums")


@pytest.mark.django_db
def test_golden_export__base_model():
    dataset, version = _import("base_model", "datasets/gov/golden/base", "Base", "Base description")
    _assert_golden(_export(dataset, version), "base_model")


@pytest.mark.django_db
def test_golden_export__prepare_and_comment():
    dataset, version = _import("prepare_and_comment", "datasets/gov/golden/prepare", "Prepare", "Prepare description")
    _assert_golden(_export(dataset, version), "prepare_and_comment")


@pytest.mark.django_db
def test_golden_export__dotted_properties():
    dataset, version = _import("dotted_properties", "datasets/gov/golden/dotted", "Dotted", "Dotted description")
    _assert_golden(_export(dataset, version), "dotted_properties")


@pytest.mark.django_db
def test_golden_export__uapi_data_service():
    dataset, version = _import("uapi_data_service", "datasets/gov/golden/service", "Service", "Service description")
    DatasetDistributionFactory(
        dataset=dataset,
        type="URL",
        download_url="https://example.com/api/v1/get-data/",
        format=FileFormat(title="Saugykla", extension="UAPI"),
    )
    _assert_golden(_export(dataset, version), "uapi_data_service")


@pytest.mark.django_db
def test_golden_export__resource_params():
    dataset, version = _import("resource_params", "datasets/gov/golden/params", "Params", "Params description")
    _assert_golden(_export(dataset, version), "resource_params")


@pytest.mark.django_db
def test_golden_export__cross_dataset_reference():
    _, provider_version = _import(
        "cross_dataset_provider", "datasets/gov/golden/provider", "Provider", "Provider description"
    )
    # The reference target is in a released version of its dataset (spec 6.4, D-025).
    Version.objects.filter(pk=provider_version.pk).update(draft=False, major=1, minor=0, patch=0)
    consumer, consumer_version = _import(
        "cross_dataset_consumer", "datasets/gov/golden/consumer", "Consumer", "Consumer description"
    )
    _assert_golden(_export(consumer, consumer_version), "cross_dataset_consumer")


@pytest.mark.django_db
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="katalogas rejects [] in property names; spinta importer accepts them",
)
def test_golden_import__array_property_names():
    _create_structure("array_property", "datasets/gov/golden/array_property", "Array", "Array description")
    assert _structure_errors() == []


INVALID_FIXTURES = [
    ("invalid_missing_base", ["Nepavyko susieti bazinio modelio"]),
    ("invalid_unresolved_ref", ["Nepavyko susieti savybės „customer“"]),
    pytest.param(
        "invalid_missing_ref",
        ["owner"],
        marks=pytest.mark.xfail(strict=True, reason="ref property without target is imported silently"),
    ),
    pytest.param(
        "invalid_unknown_type",
        ["integr"],
        marks=pytest.mark.xfail(strict=True, reason="unknown property type is imported silently"),
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "expected"), INVALID_FIXTURES)
def test_golden_import__invalid_fixture_reports_errors(name, expected):
    _create_structure(name, f"datasets/gov/golden/{name}", name, f"{name} description")
    errors = _structure_errors()
    for fragment in expected:
        assert any(fragment in error for error in errors), errors
