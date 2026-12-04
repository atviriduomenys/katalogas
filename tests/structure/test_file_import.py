"""The structure file read with Spinta and written into a draft (spec 6.6 steps 2 to 4, 6.3, 6.4, 6.9)."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from typing import Callable

from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rdflib import Graph
from rdflib.namespace import SH

from vitrina.comments.models import Comment
from vitrina.datasets.factories import DCATResourceSubclassFactory, DatasetFactory, RelationFactory
from vitrina.datasets.form_helpers import validate_dataset_name
from vitrina.orgs.factories import OrganizationFactory, WhitelistedCodeNameFactory
from vitrina.orgs.models import Organization, WhitelistedCodeName
from vitrina.datasets.models import DatasetRelation, DCATResourceSubclass, Relation
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure import spinta as spinta_adapter
from vitrina.structure.manifest import render_manifest
from vitrina.structure.manifest_build import base_targets, build_manifest, export_csv, structure_csv
from vitrina.structure.factories import VersionFactory, get_or_create_root_draft
from tests.structure.test_base_pin import _child, _information_system
from vitrina.structure.helpers import translation_map
from vitrina.structure.file_import import FileImportError, dataset_names, import_structure_file
from vitrina.structure.imports import run_structure_import, upload_structure_import
from vitrina.structure.models import Manifest, ManifestState, StructureImport, StructureImportState
from vitrina.structure.tasks import build_manifest_task, run_structure_import_task
from vitrina.structure.models import (
    BaseElement,
    DatasetHeader,
    DistributionElement,
    EnumElement,
    EnumItemElement,
    ModelElement,
    PrefixElement,
    PropertyElement,
    Version,
    VersionElement,
)
from vitrina.structure.services import (
    FrozenVersionError,
    create_draft,
    ensure_dataset_header,
    structure_error_messages,
)

GOLDEN = Path(__file__).parent / "golden"
SHAPES = Path(__file__).parent / "shacl" / "dcat-ap-3.0.1" / "shapes.ttl"
NAME = "datasets/gov/golden/basic"
HEADER = [
    "id",
    "dataset",
    "resource",
    "base",
    "model",
    "property",
    "type",
    "ref",
    "source",
    "prepare",
    "count",
    "level",
    "status",
    "visibility",
    "access",
    "uri",
    "eli",
    "title",
    "description",
]
DATASET = {"dataset": NAME, "title": "Basic", "description": "Basic description"}
BASIC = [
    DATASET,
    {"type": "prefix", "ref": "dct", "uri": "http://purl.org/dc/terms/"},
    {"type": "enum", "ref": "Status", "prepare": '"ACTIVE"'},
    {"prepare": '"INACTIVE"'},
    {"resource": "resource", "type": "csv", "source": "http://www.example.com/data.csv", "title": "Resource"},
    {"model": "Person", "ref": "id", "title": "Person", "description": "Person description"},
    {
        "property": "id",
        "type": "integer",
        "level": "5",
        "access": "open",
        "uri": "dct:identifier",
        "title": "Identifier",
    },
    {"property": "name", "type": "string", "level": "2", "access": "open", "uri": "dct:title", "title": "Name"},
    {"property": "status", "type": "string", "ref": "Status", "level": "4", "access": "open"},
    {"model": "Organization", "ref": "id", "title": "Organization"},
    {"property": "id", "type": "integer", "level": "5", "access": "open", "uri": "dct:identifier"},
    {"property": "person", "type": "ref", "ref": "Person[id]", "level": "4", "access": "open"},
]


def _csv(rows: list[dict[str, str]]) -> bytes:
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=HEADER, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({column: row.get(column, "") for column in HEADER})
    return stream.getvalue().encode("utf-8")


def _draft(name: str = NAME, organization=None) -> Version:
    """The root draft of a dataset named `name`, whose catalogue title is fixed (the header takes it, spec 6.9)."""
    dataset = DatasetFactory(
        metadata=name,
        organization=organization or OrganizationFactory(),
        title={"en": "Title", "lt": "Title"},
        description={"en": "Description", "lt": "Description"},
    )
    return get_or_create_root_draft(dataset)


def _draft_on_release(name: str = NAME) -> Version:
    """A draft whose parent is a released version holding BASIC. Its rows have a previous variation, so a change is a
    PATCH or a MAJOR, as in a real second version."""
    root = _draft(name)
    _import(root, BASIC)
    Version.objects.filter(pk=root.pk).update(draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    root.refresh_from_db()
    return create_draft(root.dataset, parent=root)


def _import(version: Version, rows: list[dict[str, str]]) -> None:
    import_structure_file(version, _csv(rows), language="lt", format="csv")


def _current_rows(version: Version, model) -> list[VersionElement]:
    """The current rows of the draft of kind `model`, in the order of the draft."""
    return list(
        VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(model), current_id__isnull=False
        )
        .prefetch_related("current")
        .order_by("pk")
    )


def _current(version: Version, model) -> dict[str, VersionElement]:
    """The current rows of the draft of kind `model`, by element name."""
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(model), current_id__isnull=False
    ).prefetch_related("current")
    return {row.current.name: row for row in rows}


def _model(version: Version, name: str) -> VersionElement:
    return _current(version, ModelElement)[f"{NAME}/{name}"]


def _property(version: Version, model: str, name: str) -> VersionElement:
    rows = VersionElement.objects.filter(
        version=version,
        element_type=ContentType.objects.get_for_model(PropertyElement),
        current_id__isnull=False,
    ).prefetch_related("current")
    return next(
        row for row in rows if row.current.name == name and row.current.model_uuid == _model(version, model).uuid
    )


def _variations(version: Version) -> set[tuple]:
    """Every row of the draft as (kind, uuid, current, previous): a new variation changes this set."""
    return {
        (row.element_type_id, row.uuid, row.current_id, row.previous_id, row.kind, json.dumps(row.change))
        for row in VersionElement.objects.filter(version=version)
    }


@pytest.mark.django_db
def test_import__writes_the_own_elements_into_the_draft():
    version = _draft()

    _import(version, BASIC)

    header = VersionElement.objects.get(version=version, element_type=ContentType.objects.get_for_model(DatasetHeader))
    assert header.current.name == NAME
    assert set(_current(version, PrefixElement)) == {"dct"}
    assert set(_current(version, EnumElement)) == {"Status"}
    assert set(_current(version, ModelElement)) == {f"{NAME}/Person", f"{NAME}/Organization"}
    assert set(_current(version, DistributionElement)) == {"resource"}
    assert {row.current.prepare for row in _current_items(version)} == {"'ACTIVE'", "'INACTIVE'"}
    person = _model(version, "Person")
    assert person.current.ref == "id"
    assert translation_map(person.current, "title") == {"lt": "Person"}
    assert _property(version, "Person", "status").current.ref == "Status"
    assert _property(version, "Person", "name").current.type == "string"


def _current_items(version: Version):
    return VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(EnumItemElement), current_id__isnull=False
    ).prefetch_related("current")


@pytest.mark.django_db
def test_import__reimport_of_the_same_file_makes_no_variation():
    version = _draft_on_release()
    before = _variations(version)

    _import(version, BASIC)

    assert _variations(version) == before
    assert not any(row.kind for row in VersionElement.objects.filter(version=version))


@pytest.mark.django_db
def test_import__reimport_of_an_export_with_ids_makes_no_variation():
    version = _draft_on_release()
    before = _variations(version)

    import_structure_file(version, _export(version), language="lt", format="csv")

    assert _variations(version) == before


@pytest.mark.django_db
def test_import__a_rename_with_the_id_is_neither_a_remove_nor_an_add():
    version = _draft_on_release()
    person = _model(version, "Person").uuid
    rows_before = VersionElement.objects.filter(version=version).count()

    def rename(row: dict[str, str]) -> None:
        if row["model"] == "Person":
            row["model"] = "Human"

    import_structure_file(version, _rewrite(_export(version), rename), language="lt", format="csv")

    renamed = _model(version, "Human")
    assert renamed.uuid == person
    assert renamed.kind == ChangeKind.MAJOR
    assert renamed.origin == version
    assert VersionElement.objects.filter(version=version, uuid=person).count() == 1
    assert not VersionElement.objects.filter(version=version, current_id__isnull=True).exists()
    assert VersionElement.objects.filter(version=version).count() == rows_before


@pytest.mark.django_db
def test_import__export_with_a_renamed_property_keeps_its_uuid_and_round_trips():
    """A golden export with one property renamed in its CSV text is imported into the next version: the property keeps
    its uuid, nothing is removed or added, and the export of that version is the renamed export (spec 6.6 step 5)."""
    first = _draft(NAME)
    import_structure_file(first, (GOLDEN / "models_properties_enums.csv").read_bytes(), language="lt", format="csv")
    exported = _export(first)
    Version.objects.filter(pk=first.pk).update(draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    first.refresh_from_db()
    second = create_draft(first.dataset, parent=first)
    uuid_before = _property(second, "Person", "name").uuid
    rows_before = VersionElement.objects.filter(version=second).count()
    uuids_before = set(VersionElement.objects.filter(version=second).values_list("uuid", flat=True))

    model = ""

    def rename(row: dict[str, str]) -> None:
        nonlocal model
        model = row["model"] or model
        if model == "Person" and row["property"] == "name":
            row["property"] = "label"

    renamed = _rewrite(exported, rename)
    import_structure_file(second, renamed, language="lt", format="csv")

    renamed_row = _property(second, "Person", "label")
    assert renamed_row.uuid == uuid_before
    assert renamed_row.kind == ChangeKind.MAJOR
    assert renamed_row.origin == second
    assert VersionElement.objects.filter(version=second).count() == rows_before
    assert set(VersionElement.objects.filter(version=second).values_list("uuid", flat=True)) == uuids_before
    assert not VersionElement.objects.filter(version=second, current_id__isnull=True).exists()
    assert _export(second).decode("utf-8").splitlines() == renamed.decode("utf-8").splitlines()


def _export(version: Version) -> bytes:
    """The draft as the CSV the app exports: the Manifest, in Lithuanian, with the element `uuid` in the `id` column."""
    return spinta_adapter.copy(spinta_adapter.flatten(render_manifest(version), "lt"), "csv")


def _rewrite(content: bytes, change: Callable[[dict[str, str]], None]) -> bytes:
    reader = csv.DictReader(io.StringIO(content.decode("utf-8")))
    rows = list(reader)
    for row in rows:
        change(row)
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=reader.fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


@pytest.mark.django_db
def test_import__changed_title_is_a_patch():
    version = _draft_on_release()
    changed = [dict(row) for row in BASIC]
    changed[5]["title"] = "Human"

    _import(version, changed)

    person = _model(version, "Person")
    assert person.kind == ChangeKind.PATCH
    assert person.change == {"title": {"old": {"lt": "Person"}, "new": {"lt": "Human"}}}


@pytest.mark.django_db
def test_import__changed_type_is_a_major_with_origin_the_draft():
    version = _draft_on_release()
    changed = [dict(row) for row in BASIC]
    changed[7]["type"] = "integer"  # property `name` string -> integer

    _import(version, changed)

    name = _property(version, "Person", "name")
    assert name.kind == ChangeKind.MAJOR
    assert name.origin == version
    assert name.change["type"] == {"old": "string", "new": "integer"}


@pytest.mark.django_db
def test_import__a_removed_row_is_deleted_in_its_draft():
    version = _draft_on_release()
    removed_uuid = _property(version, "Person", "name").uuid
    changed = [row for row in BASIC if row.get("property") != "name"]

    _import(version, changed)

    removed = VersionElement.objects.get(version=version, uuid=removed_uuid)
    assert removed.current_id is None
    assert removed.kind == ChangeKind.MAJOR
    assert removed.origin == version


@pytest.mark.django_db
def test_import__rows_of_other_datasets_are_ignored_not_rejected():
    version = _draft()
    other = [
        {"dataset": "datasets/gov/golden/provider", "title": "Provider"},
        {"model": "Region", "ref": "id", "title": "Region"},
        {"property": "id", "type": "integer", "level": "5", "access": "open"},
    ]

    _import(version, [*BASIC, *other])

    assert set(_current(version, ModelElement)) == {f"{NAME}/Person", f"{NAME}/Organization"}


@pytest.mark.django_db
def test_import__a_file_with_no_rows_of_the_dataset_is_refused():
    version = _draft()

    with pytest.raises(FileImportError, match="no rows of dataset"):
        _import(version, [{"dataset": "datasets/gov/golden/provider", "title": "Provider"}])


@pytest.mark.django_db
@pytest.mark.parametrize("status", [VersionStatus.PRE_RELEASE, VersionStatus.STABLE])
def test_import__a_released_version_is_rejected(status):
    version = VersionFactory(status=status, draft=False)

    with pytest.raises(FrozenVersionError):
        _import(version, BASIC)

    assert not VersionElement.objects.filter(version=version).exists()


@pytest.mark.django_db
def test_import__a_reference_to_another_dataset_gets_a_dependency_pin():
    provider = DatasetFactory(metadata="datasets/gov/golden/provider")
    released = VersionFactory(
        dataset=provider, status=VersionStatus.PRE_RELEASE, draft=False, major=1, minor=0, patch=0
    )
    RelationFactory(name=Relation.DEPENDENCY)
    version = _draft()
    rows = [
        DATASET,
        {"model": "Office", "ref": "id", "title": "Office"},
        {
            "property": "region",
            "type": "ref",
            "ref": "/datasets/gov/golden/provider/Region",
            "level": "4",
            "access": "open",
        },
    ]

    _import(version, rows)

    pin = DatasetRelation.objects.get(version=version)
    assert pin.part_of == provider
    assert pin.target_version == released


GOLDEN_FIXTURES = {
    "models_properties_enums": "datasets/gov/golden/basic",
    "base_model": "datasets/gov/golden/base",
    "dotted_properties": "datasets/gov/golden/dotted",
    "prepare_and_comment": "datasets/gov/golden/prepare",
    "cross_dataset_provider": "datasets/gov/golden/provider",
    "cross_dataset_consumer": "datasets/gov/golden/consumer",
}


@pytest.mark.django_db
@pytest.mark.parametrize("fixture", sorted(GOLDEN_FIXTURES))
def test_import__export_of_an_import_is_a_fixpoint(fixture):
    """Import a golden file, export it with the ids, import the export into another draft, and export again: the same
    bytes (spec 6.6 step 5, the round trip that a rename relies on)."""
    name = GOLDEN_FIXTURES[fixture]
    first = _draft(name)
    import_structure_file(first, (GOLDEN / f"{fixture}.csv").read_bytes(), language="lt", format="csv")
    exported = _export(first)

    second = _draft(name)
    import_structure_file(second, exported, language="lt", format="csv")

    assert _export(second) == exported


def _content_rows(text: str) -> list[dict[str, str]]:
    """The rows of a Manifest CSV that the import must reproduce: no id, no dataset row (its title is the catalogue's),
    no blank or closing rows (layout only)."""
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for row in reader:
        if not any(row.values()) or row["dataset"] or row["base"] == "/":
            continue
        rows.append({key: value for key, value in row.items() if key != "id"})
    return rows


@pytest.mark.django_db
@pytest.mark.parametrize("fixture", ["models_properties_enums", "base_model", "dotted_properties"])
def test_import__reads_the_golden_fixture_as_the_legacy_import_does(fixture):
    """The rows the import writes are the rows the legacy import renders, from the golden Manifest of the same file. The
    fixtures have no params and no comments, which this import does not read yet."""
    version = _draft(GOLDEN_FIXTURES[fixture])

    import_structure_file(version, (GOLDEN / f"{fixture}.csv").read_bytes(), language="lt", format="csv")

    golden = (GOLDEN / f"{fixture}.manifest.csv").read_text(encoding="utf-8")
    assert _content_rows(_export(version).decode("utf-8")) == _content_rows(golden)


@pytest.fixture
def broker():
    """The Celery enqueue of both jobs, without a broker."""
    with (
        patch.object(run_structure_import_task, "apply_async") as run_apply,
        patch.object(build_manifest_task, "apply_async") as build_apply,
    ):
        yield SimpleNamespace(run=run_apply, build=build_apply)


@pytest.mark.django_db
def test_job__reads_the_uploaded_file_and_starts_the_post_processing(broker, django_capture_on_commit_callbacks):
    version = _draft(GOLDEN_FIXTURES["models_properties_enums"])
    with django_capture_on_commit_callbacks(execute=True):
        record = upload_structure_import(version, (GOLDEN / "models_properties_enums.csv").read_bytes(), "basic.csv")

    with django_capture_on_commit_callbacks(execute=True):
        run_structure_import(record.pk, record.task_id)

    assert StructureImport.objects.get(pk=record.pk).state == StructureImportState.DONE
    assert set(_current(version, ModelElement)) == {f"{NAME}/Person", f"{NAME}/Organization"}
    manifest = Manifest.objects.get(version=version)
    assert manifest.stale is True
    assert manifest.state == ManifestState.QUEUED
    assert broker.build.call_args.kwargs["task_id"] == manifest.task_id


@pytest.mark.django_db
def test_job__reads_the_file_in_the_language_of_its_record(broker, django_capture_on_commit_callbacks):
    """The language the import form selects is kept on the record, and the job reads the texts in it (spec 6.6, 6.9)."""
    version = _draft(GOLDEN_FIXTURES["models_properties_enums"])
    with django_capture_on_commit_callbacks(execute=True):
        record = upload_structure_import(
            version, (GOLDEN / "models_properties_enums.csv").read_bytes(), "basic.csv", language="en"
        )

    with django_capture_on_commit_callbacks(execute=True):
        run_structure_import(record.pk, record.task_id)

    assert StructureImport.objects.get(pk=record.pk).language == "en"
    assert translation_map(_model(version, "Person").current, "title") == {"en": "Person"}


@pytest.mark.django_db
def test_import__a_second_import_reuses_the_dependency_pin():
    provider = DatasetFactory(metadata="datasets/gov/golden/provider")
    VersionFactory(dataset=provider, status=VersionStatus.PRE_RELEASE, draft=False, major=1, minor=0, patch=0)
    RelationFactory(name=Relation.DEPENDENCY)
    version = _draft()
    rows = [
        DATASET,
        {"model": "Office", "ref": "id", "title": "Office"},
        {
            "property": "region",
            "type": "ref",
            "ref": "/datasets/gov/golden/provider/Region",
            "level": "4",
            "access": "open",
        },
    ]
    _import(version, rows)

    _import(version, rows)

    assert DatasetRelation.objects.filter(version=version).count() == 1


@pytest.mark.django_db
def test_import__a_row_spinta_cannot_read_is_kept_and_its_message_stored():
    """A read error of Spinta is an error of the import, stored as a structure error. The check runs in the job (spec 6.6)."""
    version = _draft("datasets/gov/golden/invalid_unknown_type")

    import_structure_file(version, (GOLDEN / "invalid_unknown_type.csv").read_bytes(), language="lt", format="csv")

    assert set(_current(version, ModelElement)) == {"datasets/gov/golden/invalid_unknown_type/Order"}
    bodies = list(Comment.objects.filter(type=Comment.STRUCTURE_ERROR).values_list("body", flat=True))
    assert any("Unknown 'integr' type" in body for body in bodies)


@pytest.mark.django_db
def test_import__a_dataset_named_under_another_takes_only_its_own_rows():
    """`datasets/gov/own/ext` is a dataset of its own. Its rows are not rows of `datasets/gov/own` (spec 6.6, 6.9)."""
    version = _draft("datasets/gov/own")
    rows = [
        {"dataset": "datasets/gov/own", "title": "Own"},
        {"model": "Person", "ref": "id", "title": "Person"},
        {"property": "id", "type": "integer", "level": "5", "access": "open"},
        {"dataset": "datasets/gov/own/ext", "title": "Ext"},
        {"model": "Other", "ref": "id", "title": "Other"},
        {"property": "id", "type": "integer", "level": "5", "access": "open"},
    ]

    _import(version, rows)

    assert set(_current(version, ModelElement)) == {"datasets/gov/own/Person"}
    assert set(_current(version, PropertyElement)) == {"id"}


@pytest.mark.django_db
def test_import__takes_the_manifest_lock_before_its_element_locks():
    """The file step locks the Manifest before any element, as the post-processing job does (spec 6.5). Otherwise a re-import
    during the job deadlocks with it. Checked on the statement order: two sessions cannot share the test transaction."""
    version = _draft()
    _import(version, BASIC)
    renamed = _csv([{**row, "title": "Asmuo"} if row.get("model") == "Person" else row for row in BASIC])

    with CaptureQueriesContext(connection) as queries:
        import_structure_file(version, renamed, language="lt", format="csv")

    statements = [query["sql"] for query in queries.captured_queries]
    manifest_lock = _first(statements, lambda sql: _locks(sql, Manifest._meta.db_table))
    element_lock = _first(statements, lambda sql: _locks(sql, VersionElement._meta.db_table))
    assert manifest_lock is not None
    assert element_lock is None or manifest_lock < element_lock
    assert translation_map(_model(version, "Person").current, "title") == {"lt": "Asmuo"}


def _first(statements: list[str], match: Callable[[str], bool]) -> int | None:
    return next((index for index, sql in enumerate(statements) if match(sql)), None)


def _locks(sql: str, table: str) -> bool:
    """A statement that locks or writes a row of `table`."""
    return table in sql and (sql.startswith(("INSERT", "UPDATE")) or "FOR UPDATE" in sql)


# Formats (sl-01, D-087): each accepted format gives the elements of the CSV fixture.


@pytest.mark.django_db
@pytest.mark.parametrize(("suffix", "format_"), [("csv", "csv"), ("xlsx", "xlsx"), ("txt", "ascii")])
def test_import__each_format_gives_the_elements_of_the_csv_fixture(suffix, format_):
    """The fixture in each accepted format is read into the same rows as its CSV (the fixtures are exports of the CSV)."""
    name = GOLDEN_FIXTURES["models_properties_enums"]
    expected = _draft(name)
    import_structure_file(expected, (GOLDEN / "models_properties_enums.csv").read_bytes(), language="lt", format="csv")
    version = _draft(name)

    import_structure_file(
        version, (GOLDEN / f"models_properties_enums.{suffix}").read_bytes(), language="lt", format=format_
    )

    rows = _content_rows(_export(version).decode("utf-8"))
    assert rows
    assert rows == _content_rows(_export(expected).decode("utf-8"))


@pytest.mark.django_db
@pytest.mark.parametrize(("file_name", "suffix"), [("basic.xlsx", "xlsx"), ("BASIC.TXT", "txt")])
def test_job__reads_an_upload_in_the_format_of_its_file_name(
    file_name, suffix, broker, django_capture_on_commit_callbacks
):
    version = _draft(GOLDEN_FIXTURES["models_properties_enums"])
    data = (GOLDEN / f"models_properties_enums.{suffix}").read_bytes()
    with django_capture_on_commit_callbacks(execute=True):
        record = upload_structure_import(version, data, file_name)

    with django_capture_on_commit_callbacks(execute=True):
        run_structure_import(record.pk, record.task_id)

    stored = StructureImport.objects.get(pk=record.pk)
    assert stored.state == StructureImportState.DONE, stored.error
    assert set(_current(version, ModelElement)) == {f"{NAME}/Person", f"{NAME}/Organization"}


def _expand(curie: str, namespaces: dict[str, str]) -> str:
    prefix, _, local = curie.partition(":")
    return namespaces[prefix] + local if prefix in namespaces else curie


@pytest.mark.django_db
def test_import__a_ttl_upload_gives_the_models_and_properties_the_shapes_use():
    """The DCAT-AP shapes give the `dcat` block: its models are shape targets and its properties are shape paths (4.7)."""
    version = _draft("dcat")
    graph = Graph().parse(SHAPES, format="turtle")
    namespaces = {str(prefix): str(ns) for prefix, ns in graph.namespaces()}
    paths = {str(path) for path in graph.objects(None, SH.path)}
    targets = {str(cls) for predicate in (SH.targetClass, SH["class"]) for cls in graph.objects(None, predicate)}

    import_structure_file(version, SHAPES.read_bytes(), language="lt", format="rdf")

    models = [row.current for row in _current_rows(version, ModelElement)]
    properties = [row.current for row in _current_rows(version, PropertyElement)]
    assert {"dcat/Catalog", "dcat/Dataset"} <= {model.name for model in models}
    assert all(model.name.startswith("dcat/") for model in models)
    assert {_expand(model.uri, namespaces) for model in models} <= targets
    assert {_expand(prop.uri, namespaces) for prop in properties} <= paths
    catalog = next(model for model in models if model.name == "dcat/Catalog")
    assert "applicable_legislation[]" in {prop.name for prop in properties if prop.model_uuid == catalog.uuid}


@pytest.mark.django_db
def test_import__reimport_of_the_same_ttl_makes_no_variation():
    version = _draft("dcat")
    import_structure_file(version, SHAPES.read_bytes(), language="lt", format="rdf")
    before = _variations(version)

    import_structure_file(version, SHAPES.read_bytes(), language="lt", format="rdf")

    assert _variations(version) == before


@pytest.mark.django_db
def test_job__reads_an_uploaded_ttl_into_the_draft(broker, django_capture_on_commit_callbacks):
    version = _draft("dcat")
    with django_capture_on_commit_callbacks(execute=True):
        record = upload_structure_import(version, SHAPES.read_bytes(), "shapes.ttl")

    with django_capture_on_commit_callbacks(execute=True):
        run_structure_import(record.pk, record.task_id)

    assert StructureImport.objects.get(pk=record.pk).state == StructureImportState.DONE
    assert "dcat/Catalog" in _current(version, ModelElement)


@pytest.mark.django_db
def test_import__an_array_property_gives_its_own_row_only():
    """Spinta also reads an implied row for `languages` from `languages[]`. The file has no such row, so it is not imported."""
    version = _draft("datasets/gov/golden/array_property")

    import_structure_file(version, (GOLDEN / "array_property.csv").read_bytes(), language="lt", format="csv")

    names = {row.current.name for row in _current_rows(version, PropertyElement)}
    assert "languages" not in names
    assert "languages[]" in names


def _aprof_draft(name: str, vocab: list[str]) -> Version:
    """An APROF draft whose organization has `vocab` as its vocabulary prefixes (spec 4.7, sl-09)."""
    organization = OrganizationFactory()
    for code_name in vocab:
        WhitelistedCodeNameFactory(
            organization=organization, code_name=code_name, allowed_where=[WhitelistedCodeName.VOCAB]
        )
    dataset = DatasetFactory(
        metadata=name,
        organization=organization,
        subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.APROF),
        title={"en": "Title", "lt": "Title"},
        description={"en": "Description", "lt": "Description"},
    )
    return get_or_create_root_draft(dataset)


def _block_error(name: str) -> str:
    return f'The block "{name}" is not a vocabulary prefix (vocab row) of the organization.'


@pytest.mark.django_db
def test_import__an_aprof_whose_block_is_a_vocab_row_imports_the_shapes_elements():
    """The own block `dcat` is a vocab row. The referenced blocks (`dct`, `skos`, ...) are not vocab rows and are not checked."""
    version = _aprof_draft("dcat", vocab=["dcat"])

    import_structure_file(version, SHAPES.read_bytes(), language="lt", format="rdf")

    assert {"dcat/Catalog", "dcat/Dataset"} <= set(_current(version, ModelElement))
    assert not Comment.objects.filter(type=Comment.STRUCTURE_ERROR, object_id=version.pk).exists()


@pytest.mark.django_db
def test_import__an_aprof_whose_block_is_not_a_vocab_row_is_rejected_with_an_error_comment():
    version = _aprof_draft("dcat", vocab=[])

    with pytest.raises(FileImportError, match="is not a vocabulary prefix"):
        import_structure_file(version, SHAPES.read_bytes(), language="lt", format="rdf")

    assert _current_rows(version, ModelElement) == []
    bodies = list(
        Comment.objects.filter(type=Comment.STRUCTURE_ERROR, object_id=version.pk).values_list("body", flat=True)
    )
    assert bodies == [_block_error("dcat")]


@pytest.mark.django_db
def test_job__an_aprof_whose_vocab_row_was_removed_fails_with_the_message(broker, django_capture_on_commit_callbacks):
    version = _aprof_draft(NAME, vocab=[NAME])
    WhitelistedCodeName.objects.filter(organization=version.dataset.organization, code_name=NAME).delete()
    with django_capture_on_commit_callbacks(execute=True):
        record = upload_structure_import(version, (GOLDEN / "models_properties_enums.csv").read_bytes(), "basic.csv")

    with django_capture_on_commit_callbacks(execute=True):
        run_structure_import(record.pk, record.task_id)

    record = StructureImport.objects.get(pk=record.pk)
    assert record.state == StructureImportState.FAILED
    assert record.error == _block_error(NAME)
    assert _current_rows(version, ModelElement) == []
    assert not broker.build.called


@pytest.mark.django_db
def test_import__a_dataset_that_is_not_an_aprof_is_not_checked_against_vocab_rows():
    version = _draft("dcat")

    import_structure_file(version, SHAPES.read_bytes(), language="lt", format="rdf")

    assert "dcat/Catalog" in set(_current(version, ModelElement))


@pytest.mark.django_db
def test_import__referenced_blocks_of_an_aprof_get_no_dependency_pin():
    """The `dct` and `skos` blocks are referenced, not imported: no dataset of those names exists, so none is pinned."""
    version = _aprof_draft("dcat", vocab=["dcat"])

    import_structure_file(version, SHAPES.read_bytes(), language="lt", format="rdf")

    assert not DatasetRelation.objects.filter(version=version).exists()


IS_NAME = "datasets/gov/rc/ar"
ADDRESSES = [
    {"dataset": "addresses", "title": "Addresses", "description": "Addresses description"},
    {"model": "AdminUnit", "ref": "code", "title": "Admin unit"},
    {"property": "code", "type": "string", "level": "2", "access": "open", "title": "Code"},
    {"property": "level", "type": "string", "level": "4", "access": "open", "title": "Level"},
    {"type": "enum", "source": "apskritis", "level": "5", "access": "open", "title": "County"},
    {"type": "enum", "source": "savivaldybe", "level": "5", "access": "open", "title": "Municipality"},
    {"property": "parent", "type": "ref", "ref": "AdminUnit[code]", "level": "4", "access": "open"},
]


def _is_draft(allowed: list[str], name: str = IS_NAME) -> Version:
    """The root draft of an information system named `name`, whose organization has `allowed` as its `is` rows."""
    organization = OrganizationFactory()
    for code_name in allowed:
        WhitelistedCodeNameFactory(
            organization=organization, code_name=code_name, allowed_where=[WhitelistedCodeName.IS]
        )
    dataset = DatasetFactory(
        metadata=name,
        organization=organization,
        subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.INFORMATION_SYSTEM),
        title={"en": "Title", "lt": "Title"},
        description={"en": "Description", "lt": "Description"},
    )
    return get_or_create_root_draft(dataset)


@pytest.mark.django_db
def test_import__is_file_named_by_an_is_row_is_imported_under_that_name():
    version = _is_draft(allowed=["addresses"])

    _import(version, ADDRESSES)

    assert set(_current(version, ModelElement)) == {"addresses/AdminUnit"}
    assert set(_current(version, PropertyElement)) == {"code", "level", "parent"}
    assert {row.current.source for row in _current_items(version)} == {"apskritis", "savivaldybe"}


@pytest.mark.django_db
def test_import__is_header_keeps_the_catalogue_name_and_references_use_the_file_name():
    version = _is_draft(allowed=["addresses"])

    _import(version, ADDRESSES)

    header = VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    )
    assert header.current.name == IS_NAME
    assert _current(version, PropertyElement)["parent"].current.ref == "addresses/AdminUnit"


@pytest.mark.django_db
def test_import__is_file_named_by_the_catalogue_name_is_refused_and_lists_the_allowed_names():
    version = _is_draft(allowed=["addresses"])
    rows = [{**ADDRESSES[0], "dataset": IS_NAME}, *ADDRESSES[1:]]

    with pytest.raises(FileImportError, match="addresses"):
        _import(version, rows)

    assert _current_rows(version, ModelElement) == []
    assert _current_rows(version, PropertyElement) == []


@pytest.mark.django_db
def test_import__is_file_with_no_allowed_name_is_refused():
    version = _is_draft(allowed=[])

    with pytest.raises(FileImportError, match="allowed"):
        _import(version, ADDRESSES)

    assert _current_rows(version, ModelElement) == []


@pytest.mark.django_db
def test_import__is_row_of_another_organization_does_not_allow_the_file():
    version = _is_draft(allowed=[])
    _is_draft(allowed=["addresses"], name="datasets/gov/other/ar")

    with pytest.raises(FileImportError, match="allowed"):
        _import(version, ADDRESSES)


@pytest.mark.django_db
def test_import__is_file_naming_two_allowed_names_is_refused_and_names_both():
    version = _is_draft(allowed=["addresses", "registry"])
    rows = [*ADDRESSES, {"dataset": "registry", "title": "Registry"}]

    with pytest.raises(FileImportError, match="addresses") as error:
        _import(version, rows)

    assert "registry" in str(error.value)
    assert _current_rows(version, ModelElement) == []


@pytest.mark.django_db
def test_import__is_reimport_of_the_same_file_replaces_the_rows_without_duplicates():
    version = _is_draft(allowed=["addresses"])
    _import(version, ADDRESSES)
    before = _variations(version)

    _import(version, ADDRESSES)

    assert _variations(version) == before
    assert len(_current_rows(version, ModelElement)) == 1
    assert len(_current_rows(version, PropertyElement)) == 3
    assert len(_current_rows(version, EnumElement)) == 1
    assert len(_current_items(version)) == 2


@pytest.mark.django_db
def test_import__is_reimport_without_a_row_removes_it():
    version = _is_draft(allowed=["addresses"])
    _import(version, ADDRESSES)

    rows = [row for row in ADDRESSES if row.get("property") != "level" and row.get("type") != "enum"]

    _import(version, rows)

    assert set(_current(version, PropertyElement)) == {"code", "parent"}
    assert _current_items(version).count() == 0


@pytest.mark.django_db
def test_import__is_enum_items_with_only_a_source_get_no_error_and_no_hash_name():
    version = _is_draft(allowed=["addresses"])

    _import(version, ADDRESSES)
    build_manifest(version)

    assert structure_error_messages(version) == []
    assert not any("#" in cell for cell in _csv_column(_export_csv(version), "ref"))


@pytest.mark.django_db
def test_import__a_dataset_file_named_by_an_is_row_is_still_refused():
    version = _draft("datasets/gov/rc/adp")
    WhitelistedCodeNameFactory(organization=version.dataset.organization, code_name="addresses", allowed_where=["is"])

    with pytest.raises(FileImportError, match="no rows of dataset"):
        _import(version, ADDRESSES)


def _export_csv(version: Version) -> bytes:
    """The CSV the download gives for the draft, with the dataset of the version (D-107)."""
    return export_csv(render_manifest(version), "lt", dataset=version.dataset)


def _csv_column(content: bytes, column: str) -> list[str]:
    return [row[column] for row in csv.DictReader(io.StringIO(content.decode("utf-8"))) if row[column]]


@pytest.mark.django_db
def test_export__an_information_system_csv_is_named_by_its_is_row():
    version = _is_draft(allowed=["addresses"])
    _import(version, ADDRESSES)

    content = _export_csv(version)

    assert _csv_column(content, "dataset") == ["addresses"]
    assert _csv_column(content, "model") == ["AdminUnit"]


@pytest.mark.django_db
def test_export__an_information_system_csv_imports_back_into_the_same_draft():
    version = _is_draft(allowed=["addresses"])
    _import(version, ADDRESSES)

    import_structure_file(version, _export_csv(version), language="lt", format="csv")

    assert set(_current(version, ModelElement)) == {"addresses/AdminUnit"}
    assert _current(version, PropertyElement)["parent"].current.ref == "addresses/AdminUnit"


@pytest.mark.django_db
def test_export__an_organization_with_two_is_rows_names_the_csv_by_the_one_its_models_use():
    version = _is_draft(allowed=["addresses", "registry"])
    _import(version, [{**ADDRESSES[0], "dataset": "registry"}, *ADDRESSES[1:]])

    assert _csv_column(_export_csv(version), "dataset") == ["registry"]


@pytest.mark.django_db
def test_export__an_information_system_with_one_is_row_and_no_model_is_named_by_it():
    version = _is_draft(allowed=["addresses"])
    _import(version, [{"dataset": "addresses", "title": "Addresses"}])

    assert _csv_column(_export_csv(version), "dataset") == ["addresses"]


@pytest.mark.django_db
def test_export__an_information_system_without_an_is_row_keeps_the_catalogue_name():
    version = _is_draft(allowed=[])
    ensure_dataset_header(version, None)

    assert _csv_column(_export_csv(version), "dataset") == [IS_NAME]


@pytest.mark.django_db
def test_export__a_dataset_csv_keeps_the_catalogue_name():
    version = _draft()
    _import(version, BASIC)

    assert _csv_column(_export_csv(version), "dataset") == [NAME]


def test_dataset_names__lists_the_datasets_of_the_file_in_order():
    header = (GOLDEN / "models_properties_enums.csv").read_text(encoding="utf-8").splitlines()[0]
    content = "\n".join(
        [
            header,
            ",datasets/gov/x/first,,,,,,,,,,,,,,,,First,First",
            ",datasets/gov/x/second,,,,,,,,,,,,,,,,Second,Second",
        ]
    )
    assert dataset_names(content.encode("utf-8"), "csv") == ["datasets/gov/x/first", "datasets/gov/x/second"]


@pytest.mark.django_db
def test_import__a_dotted_property_under_an_implied_one_is_written_under_its_model():
    """Spinta implies `admin_unit.name` from `admin_unit.name@lt`. The implied row has no index, so it is read before its
    parent `admin_unit`: the child still gets the model (dsa.csv of bug-12, R8)."""
    version = _draft()
    rows = [
        DATASET,
        {"model": "Apskritis", "ref": "code", "title": "Apskritis"},
        {"property": "code", "type": "integer", "level": "5", "access": "open"},
        {"property": "admin_unit", "type": "ref", "ref": "Apskritis[code]", "level": "4", "access": "open"},
        {"property": "admin_unit.code", "type": "integer"},
        {"property": "admin_unit.name@lt", "type": "string"},
    ]

    _import(version, rows)

    assert _property(version, "Apskritis", "admin_unit.name@lt").current.type == "string"


BUG12 = GOLDEN / "bug12"
CHAIN_IS = "datasets/gov/rc/ar"
CHAIN_DATASET = "datasets/gov/rc/ar/uapi/addr"


def _chain_organization() -> Organization:
    """The organization of the chain: `locn` is a vocab row, `addresses` an is row (bug-12, spec 4.4, 4.7)."""
    organization = OrganizationFactory(name="datasets/gov/rc/")
    WhitelistedCodeNameFactory(organization=organization, code_name="locn", allowed_where=[WhitelistedCodeName.VOCAB])
    WhitelistedCodeNameFactory(organization=organization, code_name="addresses", allowed_where=[WhitelistedCodeName.IS])
    return organization


def _chain_draft(name: str, subclass: str, organization: Organization) -> Version:
    dataset = DatasetFactory(
        metadata=name,
        organization=organization,
        subclass=DCATResourceSubclassFactory(name=subclass),
        title={"en": "Title", "lt": "Title"},
        description={"en": "Description", "lt": "Description"},
    )
    return get_or_create_root_draft(dataset)


def _base_names(version: Version) -> dict[str, str]:
    """The base name of each model of the draft, by model name (`""` when the model has no base row)."""
    bases = {row.current.model_uuid: row.current.name for row in _current_rows(version, BaseElement)}
    return {name: bases.get(row.uuid, "") for name, row in _current(version, ModelElement).items()}


def _pins(version: Version) -> set[str]:
    """The names of the datasets the draft depends on, by a dependency pin."""
    rows = DatasetRelation.objects.filter(version=version, relation__name=Relation.DEPENDENCY)
    return {row.part_of.name for row in rows}


def _chain_import(version: Version, path: Path) -> None:
    import_structure_file(version, path.read_bytes(), language="lt", format="csv")


@pytest.mark.django_db
def test_import__vocab_locn_block_writes_its_models_properties_and_rdfs_prefix():
    """R5: the `locn` block is written (25 properties), the other blocks are ignored, and the file has no import error."""
    version = _chain_draft("locn", DCATResourceSubclass.APROF, _chain_organization())

    _chain_import(version, GOLDEN / "vocab_locn.csv")

    assert set(_current(version, ModelElement)) == {
        "locn/AdminUnit",
        "locn/LocatorDesignator",
        "locn/Address",
        "locn/Geometry",
    }
    assert len(_current_rows(version, PropertyElement)) == 25
    assert "rdfs" in {row.current.name for row in _current_rows(version, PrefixElement)}
    assert structure_error_messages(version) == []


@pytest.mark.django_db
def test_import__kdsa_with_base_cells_links_each_is_model_to_the_aprof_model():
    """R7: the IS model with a `base` cell gets the `locn` model as its base, and a dependency pin to `locn`."""
    organization = _chain_organization()
    vocab = _chain_draft("locn", DCATResourceSubclass.APROF, organization)
    _chain_import(vocab, GOLDEN / "vocab_locn.csv")
    RelationFactory(name=Relation.DEPENDENCY)
    information_system = _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)

    _chain_import(information_system, BUG12 / "kdsa_base.csv")

    assert _base_names(information_system)["addresses/AdminUnit"] == "locn/AdminUnit"
    assert _base_names(information_system)["addresses/Location"] == ""
    assert _pins(information_system) == {"locn"}
    assert structure_error_messages(information_system) == []


@pytest.mark.django_db
def test_import__vocab_then_kdsa_then_dsa_make_the_base_chain_without_errors():
    """R5 to R8, in the order of the demo: each file is imported once, and each base resolves and is pinned."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    vocab = _chain_draft("locn", DCATResourceSubclass.APROF, organization)
    _chain_import(vocab, GOLDEN / "vocab_locn.csv")
    information_system = _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)
    _chain_import(information_system, BUG12 / "kdsa_base.csv")
    dataset = _chain_draft(CHAIN_DATASET, DCATResourceSubclass.DATASET, organization)

    _chain_import(dataset, BUG12 / "dsa.csv")

    bases = _base_names(dataset)
    assert bases and set(bases.values()) == {"addresses/Location"}
    assert _pins(dataset) == {CHAIN_IS}
    assert structure_error_messages(dataset) == []


@pytest.mark.django_db
def test_import__a_dataset_name_of_the_chain_passes_the_form_rule():
    """The DATASET of the chain is under the organization namespace, so the form accepts its name (bug-12, step 9)."""
    organization = _chain_organization()

    validate_dataset_name(CHAIN_DATASET, dataset=None, organization=organization)


@pytest.mark.django_db
def test_export__an_information_system_with_a_base_imports_back_with_the_base():
    """The round trip (D-107) keeps the base row of a model: the export imports back into the same draft, base included."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    vocab = _chain_draft("locn", DCATResourceSubclass.APROF, organization)
    _chain_import(vocab, GOLDEN / "vocab_locn.csv")
    information_system = _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)
    _chain_import(information_system, BUG12 / "kdsa_base.csv")
    before = _base_names(information_system)

    import_structure_file(information_system, _export_csv(information_system), language="lt", format="csv")

    assert _base_names(information_system) == before
    assert structure_error_messages(information_system) == []


@pytest.mark.django_db
def test_export__a_base_of_another_dataset_is_written_as_an_absolute_name():
    """D-107: a base of another dataset is a `/` name in the CSV (spec 4.4.1); a base of the own dataset is not."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    _chain_import(_chain_draft("locn", DCATResourceSubclass.APROF, organization), GOLDEN / "vocab_locn.csv")
    information_system = _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)
    _chain_import(information_system, BUG12 / "kdsa_base.csv")

    assert _csv_column(_export_csv(information_system), "base") == ["/locn/AdminUnit", "/"]


ADDRESS_LOCATION = [
    {"dataset": "addresses", "title": "Addresses", "description": "Addresses description"},
    {"model": "Location", "ref": "code", "title": "Location"},
    {"property": "code", "type": "string", "level": "2", "access": "open", "title": "Code"},
]
CHAIN_BASE = [
    {"base": "/addresses/Location", "ref": "code"},
    {"model": "Office", "ref": "code", "title": "Office"},
    {"property": "code", "type": "integer", "level": "5", "access": "open", "title": "Code"},
]


def _is_holding_location(organization: Organization, name: str) -> Version:
    """An information system draft named `name` in `organization`, whose draft holds `addresses/Location`."""
    version = _chain_draft(name, DCATResourceSubclass.INFORMATION_SYSTEM, organization)
    _import(version, ADDRESS_LOCATION)
    return version


def _dsa_with_base(organization: Organization) -> Version:
    """The DATASET of the chain in `organization`, whose one model has the base `/addresses/Location`."""
    version = _chain_draft(CHAIN_DATASET, DCATResourceSubclass.DATASET, organization)
    _import(version, [CHAIN_HEADER, *CHAIN_BASE])
    return version


CHAIN_HEADER = {"dataset": CHAIN_DATASET, "title": "Addr", "description": "Addr description"}


@pytest.mark.django_db
def test_import__a_base_held_by_one_information_system_of_the_organization_is_pinned_to_it():
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    holder = _is_holding_location(organization, CHAIN_IS)

    version = _dsa_with_base(organization)

    assert _base_names(version)[f"{CHAIN_DATASET}/Office"] == "addresses/Location"
    assert _pins(version) == {CHAIN_IS}
    assert DatasetRelation.objects.get(version=version).part_of == holder.dataset
    assert structure_error_messages(version) == []


@pytest.mark.django_db
def test_import__a_base_held_by_two_information_systems_gets_no_pin_and_the_error_names_both():
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    _is_holding_location(organization, CHAIN_IS)
    _is_holding_location(organization, "datasets/gov/rc/other")

    version = _dsa_with_base(organization)

    assert _pins(version) == set()
    messages = structure_error_messages(version)
    assert len(messages) == 1
    assert CHAIN_IS in messages[0] and "datasets/gov/rc/other" in messages[0]


@pytest.mark.django_db
def test_import__a_base_no_information_system_holds_gets_no_pin():
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)

    version = _dsa_with_base(organization)

    assert _pins(version) == set()


@pytest.mark.django_db
def test_import__a_base_whose_prefix_is_no_is_row_gets_no_pin():
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    _is_holding_location(organization, CHAIN_IS)
    WhitelistedCodeName.objects.filter(organization=organization, code_name="addresses").delete()

    version = _dsa_with_base(organization)

    assert _pins(version) == set()


@pytest.mark.django_db
def test_import__a_base_no_owner_has_is_keeps_its_read_message():
    """A name with no owner is a missing link: its read message stays (D-109)."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)

    version = _chain_draft(CHAIN_DATASET, DCATResourceSubclass.DATASET, organization)
    _import(version, [CHAIN_HEADER, {"base": "/nowhere/Location", "ref": "code"}, *CHAIN_BASE[1:]])

    assert _pins(version) == set()
    messages = structure_error_messages(version)
    assert len(messages) == 1
    assert "nowhere/Location" in messages[0]


@pytest.mark.django_db
def test_import__a_base_is_pinned_from_a_dataset_of_another_organization():
    RelationFactory(name=Relation.DEPENDENCY)
    _is_holding_location(_chain_organization(), CHAIN_IS)

    version = _dsa_with_base(OrganizationFactory())

    assert _pins(version) == {CHAIN_IS}


@pytest.mark.django_db
def test_import__a_base_is_pinned_to_the_latest_release_of_its_information_system():
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    root = _is_holding_location(organization, CHAIN_IS)
    Version.objects.filter(pk=root.pk).update(draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    root.refresh_from_db()
    create_draft(root.dataset, parent=root)

    version = _dsa_with_base(organization)

    assert DatasetRelation.objects.get(version=version).target_version == root


def _released_without_number(version: Version) -> None:
    """Releases an APROF draft with no number (spec 5.7, D-094). Set directly: `release_draft` is blocked by the skos check
    errors of the vocab file (D-105)."""
    Version.objects.filter(pk=version.pk).update(
        draft=False, status=VersionStatus.PRE_RELEASE, released=timezone.now(), major=None, minor=None, patch=None
    )
    version.refresh_from_db()


def _released_with_number(version: Version, major: int) -> None:
    Version.objects.filter(pk=version.pk).update(
        draft=False, status=VersionStatus.PRE_RELEASE, released=timezone.now(), major=major, minor=0, patch=0
    )
    version.refresh_from_db()


def _job_messages_naming(version: Version, name: str) -> list[str]:
    """The structure error messages of `version` that name `name`, as the job wrote them (bug-12 subtask 04)."""
    return [message for message in structure_error_messages(version) if name in message]


@pytest.mark.django_db
def test_job__a_base_pinned_to_a_released_vocab_is_not_reported():
    """(a) The pin resolves `locn/AdminUnit` in the released vocab, so the job reports no "not found" for it."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    vocab = _chain_draft("locn", DCATResourceSubclass.APROF, organization)
    _chain_import(vocab, GOLDEN / "vocab_locn.csv")
    _released_without_number(vocab)
    information_system = _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)
    _chain_import(information_system, BUG12 / "kdsa_base.csv")

    build_manifest(information_system)

    assert _pins(information_system) == {"locn"}
    assert _job_messages_naming(information_system, "locn/AdminUnit") == []


@pytest.mark.django_db
def test_job__a_base_pinned_to_an_unreleased_vocab_is_not_reported():
    """(b) The pin is to the vocab's open draft (both unreleased), which the job copies: no "not found" for it."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    vocab = _chain_draft("locn", DCATResourceSubclass.APROF, organization)
    _chain_import(vocab, GOLDEN / "vocab_locn.csv")
    information_system = _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)
    _chain_import(information_system, BUG12 / "kdsa_base.csv")

    build_manifest(information_system)

    assert _pins(information_system) == {"locn"}
    assert _job_messages_naming(information_system, "locn/AdminUnit") == []


@pytest.mark.django_db
def test_job__a_base_missing_from_the_released_vocab_is_still_reported():
    """(c) The pin resolves to the released vocab, which has no `locn/Missing`, so the job still reports it."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    vocab = _chain_draft("locn", DCATResourceSubclass.APROF, organization)
    _chain_import(vocab, GOLDEN / "vocab_locn.csv")
    _released_without_number(vocab)
    information_system = _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)
    content = (BUG12 / "kdsa_base.csv").read_bytes().replace(b",,,/locn/AdminUnit,", b",,,/locn/Missing,")
    import_structure_file(information_system, content, language="lt", format="csv")

    build_manifest(information_system)

    assert _pins(information_system) == {"locn"}
    assert len(_job_messages_naming(information_system, "locn/Missing")) == 1


@pytest.mark.django_db
def test_job__a_base_of_an_information_system_released_without_a_number_is_not_reported():
    """(e) The IS released without a number has the DSA's base `addresses/Location`: the job reports nothing (D-111)."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    holder = _is_holding_location(organization, CHAIN_IS)
    _released_without_number(holder)
    version = _dsa_with_base(organization)

    build_manifest(version)

    assert _pins(version) == {CHAIN_IS}
    assert _job_messages_naming(version, "addresses/Location") == []


@pytest.mark.django_db
def test_job__a_base_pinned_to_a_numbered_release_of_the_information_system_is_not_reported():
    """The IS released with major 1 has the DSA's base `addresses/Location` (architect-2 fact 3)."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    holder = _is_holding_location(organization, CHAIN_IS)
    _released_with_number(holder, 1)
    create_draft(holder.dataset, parent=holder)
    version = _dsa_with_base(organization)

    build_manifest(version)

    assert _pins(version) == {CHAIN_IS}
    assert _job_messages_naming(version, "addresses/Location") == []


@pytest.mark.django_db
def test_job__a_base_pinned_to_a_numbered_release_of_an_aprof_is_not_reported():
    """(f) The APROF released with major 1 has the kdsa's base `/locn/AdminUnit`: the job reports nothing (D-111)."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    vocab = _chain_draft("locn", DCATResourceSubclass.APROF, organization)
    _chain_import(vocab, GOLDEN / "vocab_locn.csv")
    _released_with_number(vocab, 1)
    information_system = _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)
    _chain_import(information_system, BUG12 / "kdsa_base.csv")

    build_manifest(information_system)

    assert _pins(information_system) == {"locn"}
    assert _job_messages_naming(information_system, "locn/AdminUnit") == []


@pytest.mark.django_db
def test_job__a_reference_to_a_numbered_release_of_a_dataset_is_not_reported():
    """(g) The DATASET released with major 1 has the model that another DSA references: the job reports nothing (D-111)."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    provider = _chain_draft(CHAIN_DATASET, DCATResourceSubclass.DATASET, organization)
    _import(provider, [CHAIN_HEADER, {"model": "Office", "ref": "code", "title": "Office"}, *CHAIN_BASE[2:]])
    _released_with_number(provider, 1)
    consumer = _chain_draft("datasets/gov/rc/ar/uapi/consumer", DCATResourceSubclass.DATASET, organization)
    _import(
        consumer,
        [
            {"dataset": "datasets/gov/rc/ar/uapi/consumer", "title": "Consumer", "description": "Consumer description"},
            {"model": "Visit", "ref": "code", "title": "Visit"},
            {"property": "code", "type": "integer", "level": "5", "access": "open", "title": "Code"},
            {"property": "office", "type": "ref", "ref": f"/{CHAIN_DATASET}/Office", "level": "4", "access": "open"},
        ],
    )

    build_manifest(consumer)

    assert _pins(consumer) == {CHAIN_DATASET}
    assert _job_messages_naming(consumer, f"{CHAIN_DATASET}/Office") == []


@pytest.mark.django_db
def test_import__a_pin_to_a_draft_is_kept_when_the_draft_is_released():
    """(h) The pin is to the vocab's draft. Its release is in place, so the same row now holds the release."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    vocab = _chain_draft("locn", DCATResourceSubclass.APROF, organization)
    _chain_import(vocab, GOLDEN / "vocab_locn.csv")
    information_system = _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)
    _chain_import(information_system, BUG12 / "kdsa_base.csv")
    assert DatasetRelation.objects.get(version=information_system).target_version == vocab
    _released_without_number(vocab)

    _chain_import(information_system, BUG12 / "kdsa_base.csv")

    assert DatasetRelation.objects.get(version=information_system).target_version == vocab
    build_manifest(information_system)
    assert _job_messages_naming(information_system, "locn/AdminUnit") == []


@pytest.mark.django_db
def test_base_targets_are_the_pinned_versions_of_the_datasets_the_base_rows_name():
    """R3: the base rows of kdsa name `locn`, so its copy takes the pinned `locn` draft as a base (spec 6.9)."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    vocab = _chain_draft("locn", DCATResourceSubclass.APROF, organization)
    _chain_import(vocab, GOLDEN / "vocab_locn.csv")
    information_system = _chain_draft(CHAIN_IS, DCATResourceSubclass.INFORMATION_SYSTEM, organization)
    _chain_import(information_system, BUG12 / "kdsa_base.csv")

    assert base_targets(information_system) == [vocab]


@pytest.mark.django_db
def test_import__a_draft_with_no_base_takes_its_information_system_on_import():
    """R6: a draft made before its information system had a version has no base. Its next import pins the open draft."""
    information_system = _information_system()
    dataset = _child(information_system)
    draft = create_draft(dataset)
    Version.objects.filter(pk=draft.pk).update(base=None)
    draft.refresh_from_db()

    _import(draft, [{"dataset": dataset.name, "title": "Addr", "description": "Addr description"}])

    assert Version.objects.get(pk=draft.pk).base == Version.objects.get(dataset=information_system, draft=True)


@pytest.mark.django_db
def test_job__a_dataset_with_a_pinned_base_imports_its_csv_back_with_no_error():
    """(i) After the job, the CSV of the DSA imports back into the same draft: no error, the same own models (D-111)."""
    organization = _chain_organization()
    RelationFactory(name=Relation.DEPENDENCY)
    holder = _is_holding_location(organization, CHAIN_IS)
    _released_without_number(holder)
    version = _dsa_with_base(organization)
    build_manifest(version)
    models = set(_current(version, ModelElement))

    import_structure_file(version, structure_csv(version), language="lt", format="csv")

    assert structure_error_messages(version) == []
    assert set(_current(version, ModelElement)) == models
