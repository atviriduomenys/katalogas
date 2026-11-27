"""`render_manifest`: own rows of a version as a `simple` document (spec 6.5, 6.8)."""

from __future__ import annotations

import ast
import csv
import io
from pathlib import Path

import pytest

from tests.structure.test_golden_export import (  # noqa: F401 (the fixture seeds the uuids)
    GOLDEN_DIR,
    _create_structure,
    _seeded_uuids,
    _structure_errors,
)
from django.contrib.contenttypes.models import ContentType

from vitrina.resources.factories import DatasetDistributionFactory, FileFormat
from vitrina.structure import services
from vitrina.structure import spinta as adapter
from vitrina.structure.factories import MetadataFactory
from vitrina.structure.manifest import COLUMNS, render_manifest
from vitrina.structure.models import Prefix

MANIFEST_SECTIONS = ("spinta", "manifest")

# The column that holds the name of an element, which the path has (exchange 4.5).
NAME_COLUMN = {
    "dataset": "dataset",
    "resource": "resource",
    "base": "base",
    "model": "model",
    "property": "property",
    "prefix": "ref",
    "enum": "ref",
    "param": "ref",
    "scope": "ref",
}
# The keyword of an extra dimension, which is not stored in `given` (exchange 4.5).
KEYWORD_COLUMN = {"prefix": "type", "enum": "type", "scope": "type", "comment": "type"}

GOLDEN_CASES = [
    ("models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description"),
    ("base_model", "datasets/gov/golden/base", "Base", "Base description"),
    ("prepare_and_comment", "datasets/gov/golden/prepare", "Prepare", "Prepare description"),
    ("dotted_properties", "datasets/gov/golden/dotted", "Dotted", "Dotted description"),
    ("resource_params", "datasets/gov/golden/params", "Params", "Params description"),
    ("uapi_data_service", "datasets/gov/golden/service", "Service", "Service description"),
]

# The byte-level check fails for these cases, because of Spinta's CSV writer (a Spinta change, then remove the xfail).
CSV_GAPS = {
    "models_properties_enums": "Spinta's CSV writer writes `/` separator rows (defect 1).",
    "base_model": "Spinta's CSV writer writes `/` separator rows (defect 1), and gives City the uri of its base.",
    "resource_params": "Spinta's CSV writer writes `/` separator rows (defect 1), and drops the `id` of params.",
    "uapi_data_service": "Spinta's CSV writer writes `/` separator rows (defect 1), and drops the `id` of params.",
}
# The round trip fails for these cases, because the writer or the reader changes an element.
ROUND_TRIP_GAPS = {
    "base_model": "Spinta's CSV writer gives City the uri of its base Location.",
    "dotted_properties": "Spinta's reader nests `contact.name` under `contact`, so its parent changes.",
    "resource_params": "Spinta's CSV writer drops the `id` of params.",
    "uapi_data_service": "Spinta's CSV writer drops the `id` of params.",
}


def _with_gaps(gaps: dict[str, str]) -> list:
    """The golden cases, each marked xfail (strict) when one of `gaps` makes it fail."""
    return [
        pytest.param(*case, marks=pytest.mark.xfail(strict=True, raises=AssertionError, reason=gaps[case[0]]))
        if case[0] in gaps
        else case
        for case in GOLDEN_CASES
    ]


def _version(name: str, dataset_name: str, title: str, description: str):
    """Import a golden fixture into a version of its own, as a dataset is imported in the app."""
    _, version = _create_structure(name, dataset_name, title, description)
    assert _structure_errors() == []
    return version


def _golden_bytes(name: str) -> bytes:
    return (GOLDEN_DIR / f"{name}.export.csv").read_bytes()


def _manifest_golden_bytes(name: str) -> bytes:
    """The CSV that Spinta writes for the Manifest: the blank rows of the writer, and no `/` rows (defect 2)."""
    return (GOLDEN_DIR / f"{name}.manifest.csv").read_bytes()


def _golden_rows(name: str) -> list[dict[str, str]]:
    """The rows of a golden export that have an `id`, that is the element rows (blank and `/` rows have none)."""
    text = _golden_bytes(name).decode("utf-8")
    return [row for row in csv.DictReader(io.StringIO(text)) if row["id"]]


def _elements(doc: dict):
    for type_, elements in doc.items():
        if type_ not in MANIFEST_SECTIONS:
            for path, element in elements.items():
                yield type_, path, element


def _content(doc: dict) -> dict[tuple[str, str], tuple[dict, dict]]:
    """The `given` and the parent of each element, by type and path. The index and `implied` are left out."""
    return {(type_, path): (element["given"], element["parent"]) for type_, path, element in _elements(doc)}


def _by_uuid(doc: dict) -> dict[str, tuple[str, str, dict]]:
    return {element["given"]["id"]: (type_, path, element) for type_, path, element in _elements(doc)}


def _assert_rows_match_render(doc: dict, name: str) -> None:
    """Every golden row is an element of `doc`, with the same cells, the same name, and the same order (6.8).

    The golden export is the oracle. The check does not use the Spinta writer, so it tests the rows of `doc`.
    """
    by_uuid = _by_uuid(doc)
    rows = _golden_rows(name)
    for row in rows:
        assert row["id"] in by_uuid, f"no element for the row {row}"
        type_, path, element = by_uuid[row["id"]]
        skip = {"id", NAME_COLUMN.get(type_), KEYWORD_COLUMN.get(type_)}
        expected = {column: value for column, value in row.items() if value and column not in skip}
        given = {column: value for column, value in element["given"].items() if column != "id"}
        assert given == expected, (type_, path)
        if type_ in NAME_COLUMN and type_ != "enum":
            parent_path = element["parent"]["path"]
            name_of_path = path if element["parent"]["type"] == "manifest" else path[len(parent_path) + 1 :]
            assert row[NAME_COLUMN[type_]] == name_of_path, (type_, path)

    own = [row["id"] for row in rows if by_uuid[row["id"]][2]["index"] is not None]
    indexed = sorted(
        (element["index"], element["given"]["id"]) for _type, _path, element in _elements(doc) if element["index"]
    )
    assert [uuid for _index, uuid in indexed] == own


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "dataset_name", "title", "description"), GOLDEN_CASES)
def test_render_manifest_rows_match_golden_export(name, dataset_name, title, description):
    version = _version(name, dataset_name, title, description)

    _assert_rows_match_render(render_manifest(version), name)


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "dataset_name", "title", "description"), _with_gaps(CSV_GAPS))
def test_csv_of_render_manifest_equals_manifest_golden(name, dataset_name, title, description):
    version = _version(name, dataset_name, title, description)

    assert adapter.copy(render_manifest(version), "csv") == _manifest_golden_bytes(name)


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "dataset_name", "title", "description"), _with_gaps(ROUND_TRIP_GAPS))
def test_round_trip_of_csv_of_render_manifest(name, dataset_name, title, description):
    version = _version(name, dataset_name, title, description)
    doc = render_manifest(version)

    assert _content(adapter.copy(adapter.copy(doc, "csv"), "csv")) == _content(doc)


@pytest.mark.django_db
def test_render_manifest_rows_match_golden_export__cross_dataset_reference():
    provider = _version("cross_dataset_provider", "datasets/gov/golden/provider", "Provider", "Provider description")
    consumer = _version("cross_dataset_consumer", "datasets/gov/golden/consumer", "Consumer", "Consumer description")

    # The provider's Region is a dependency: it is included, and it has no index (6.5).
    doc = adapter.copy(render_manifest(consumer), "simple", include=[render_manifest(provider)])

    _assert_rows_match_render(doc, "cross_dataset_consumer")


@pytest.mark.django_db
def test_render_manifest__model_names_its_base_element():
    version = _version("base_model", "datasets/gov/golden/base", "Base", "Base description")

    doc = render_manifest(version)

    assert doc["model"]["datasets/gov/golden/base/City"]["base"] == "datasets/gov/golden/base/Location"
    assert "base" not in doc["model"]["datasets/gov/golden/base/Country"]
    rows = csv.DictReader(io.StringIO(adapter.copy(doc, "csv").decode("utf-8")))
    assert [row["base"] for row in rows if row["base"] not in ("", "/")] == ["Location"]


@pytest.mark.django_db
def test_render_manifest__prefix_without_name_is_not_rendered():
    version = _version("base_model", "datasets/gov/golden/base", "Base", "Base description")
    locn = Prefix.objects.get(metadata_version=version, name="locn")
    blank = Prefix.objects.create(
        name="", uri="", content_type=locn.content_type, object_id=locn.object_id, metadata_version=version
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(Prefix),
        object_id=blank.pk,
        dataset=version.dataset,
        metadata_version=version,
        name="",
        uri="",
        order=99,
    )

    doc = render_manifest(version)

    assert any(path.split("/")[-1] == "locn" for path in doc["prefix"])
    assert [path for path in doc["prefix"] if path.split("/")[-1] == ""] == []
    adapter.copy(doc, "csv")


@pytest.mark.django_db
def test_render_manifest__distribution_without_metadata_is_not_rendered():
    version = _version("uapi_data_service", "datasets/gov/golden/service", "Service", "Service description")
    DatasetDistributionFactory(
        dataset=version.dataset,
        type="URL",
        download_url="https://example.com/api/v1/get-data/",
        format=FileFormat(title="Saugykla", extension="UAPI"),
    )

    doc = render_manifest(version)

    _assert_rows_match_render(doc, "uapi_data_service")
    assert len([1 for _type, _path, _element in _elements(doc) if _type == "resource"]) == 2


@pytest.mark.django_db
def test_render_manifest__one_index_sequence_over_all_types_and_checks_clean():
    version = _version("resource_params", "datasets/gov/golden/params", "Params", "Params description")

    doc = render_manifest(version)

    indexes = sorted(element["index"] for _type, _path, element in _elements(doc))
    assert indexes == list(range(1, len(indexes) + 1))
    assert adapter.check(doc) == []


@pytest.mark.django_db
def test_render_manifest__element_shape():
    version = _version("models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description")

    doc = render_manifest(version)

    assert doc["manifest"]["<memory>"]["columns"] == COLUMNS
    assert doc["manifest"]["<memory>"]["parent"] is None
    for _type, _path, element in _elements(doc):
        assert element["implied"] is None
        assert element["errors"] == []
        assert element["parent"] is not None
        assert all(isinstance(value, str) and value for value in element["given"].values())


@pytest.mark.django_db
def test_render_manifest__same_rows_give_the_same_document():
    version = _version("base_model", "datasets/gov/golden/base", "Base", "Base description")

    assert render_manifest(version) == render_manifest(version)


@pytest.mark.django_db
def test_render_manifest__links_a_base_and_keeps_its_dependency():
    base = _version("base_model", "datasets/gov/golden/base", "Base", "Base description")
    own = _version("manifest_own_base", "datasets/gov/golden/own", "Own", "")
    errors: list[str] = []

    linked = adapter.copy(
        render_manifest(own),
        "simple",
        base=[render_manifest(base)],
        base_visibility=["public", "package"],
        on_error=lambda error, _raised: errors.append(error["code"]),
    )
    doc = adapter.copy(linked, "simple", include=[render_manifest(base)])

    assert errors == []
    assert linked["model"]["datasets/gov/golden/own/Country"]["implied"]["base"] == "datasets/gov/golden/base/Country"
    assert adapter.check(doc) == []


def test_render_manifest__columns_are_the_columns_of_the_table_export():
    assert COLUMNS == services.DATASET


def test_render_manifest__does_not_read_the_table_export():
    tree = ast.parse((Path(__file__).resolve().parents[2] / "vitrina/structure/manifest.py").read_text("utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names}
    modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}

    assert "datasets_to_tabular" not in names | imported
    assert "vitrina.structure.services" not in modules
