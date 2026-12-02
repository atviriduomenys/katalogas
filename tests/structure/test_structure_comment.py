"""The structure comment rows of a version: dual write, identity, parent link, the enum drop, the render, the restore,
copy on write and the backfill (spec 6.2, 6.5, 6.8 Phase 3, 6.9; task 35-0-1)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.helpers import as_lt
from tests.structure.helpers import restore_legacy_metadata
from vitrina.comments.models import Comment
from vitrina.structure import ChangeKind
from vitrina.structure.changes import kind_of
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import (
    BaseElement,
    DatasetHeader,
    DistributionElement,
    Metadata,
    ModelElement,
    PropertyElement,
    StructureComment,
    Version,
    VersionElement,
)
from vitrina.structure.services import comment_uuid, create_draft, edit_element

backfill = importlib.import_module("vitrina.structure.migrations.0051_structure_comment_backfill")

PERSON = "Person"
# The uuid of the model in each draft. Without it a new draft gets a new model uuid, and so new comment uuids.
PERSON_ID = "5c1e0a8e-3333-4a6b-8f7a-000000000001"
# The uuid of the dataset header in each draft, as `PERSON_ID` is for the model.
DATASET_ID = "5c1e0a8e-3333-4a6b-8f7a-000000000002"


def _comment(**cells) -> dict:
    """A comment row, as the table writes it: it is under the row above it."""
    return {"type": "comment", **cells}


def _with_comments(model: str, *comments: dict, **cells) -> list[dict]:
    """A model with its comments, then its key property, so the comments are under the model."""
    [model_row, *property_rows] = _model(model, **cells)
    return [model_row, *comments, *property_rows]


def _rows(version: Version):
    return VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(StructureComment), current_id__isnull=False
    )


def _legacy(version: Version) -> list[Metadata]:
    return list(
        Metadata.objects.filter(
            content_type=ContentType.objects.get_for_model(Comment), metadata_version=version
        ).order_by("order", "pk")
    )


def _translations(element: StructureComment) -> dict[str, dict[str, str]]:
    rows = element.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


def _content(row: VersionElement) -> tuple:
    element = row.current
    return (
        element.uri,
        element.parent_uuid,
        element.parent_element_type_id,
        element.ref,
        element.source,
        element.prepare,
        element.level_given,
        element.status,
        element.access,
        _translations(element),
    )


def _forget_comments() -> None:
    """Makes the comment rows look like old ones: none, as before the import wrote them."""
    VersionElement.objects.filter(element_type=ContentType.objects.get_for_model(StructureComment)).delete()
    StructureComment.objects.all().delete()


def _released(version: Version) -> Version:
    Version.objects.filter(pk=version.pk).update(draft=False, major=1, minor=0, patch=0)
    version.refresh_from_db()
    return version


def _type_of(element_model) -> int:
    return ContentType.objects.get_for_model(element_model).pk


@pytest.mark.django_db
def test_import_writes_one_metadata_row_and_one_comment_row_with_the_same_content():
    dataset = _dataset(_name("comment-dual"))
    version = _import(
        dataset,
        _csv(
            _name("comment-dual"),
            rows=_with_comments(
                PERSON,
                _comment(
                    ref="type",
                    prepare='update(property: "id", type: "")',
                    level="3",
                    access="public",
                    uri="http://example.com/c",
                    source="src",
                    title="Pastaba",
                    description="Aprašymas",
                ),
            ),
        ),
    )

    [meta] = _legacy(version)
    [row] = _rows(version)
    element = row.current
    assert element.uuid == meta.uuid == row.uuid
    assert (element.ref, meta.ref) == ("type", "type")
    assert element.status == (meta.status.codename if meta.status else "")
    assert (element.prepare, meta.prepare) == ('update(property: "id", type: "")', 'update(property: "id", type: "")')
    assert (element.level_given, meta.level_given) == (3, 3)
    assert (element.access, meta.access) == ("public", 2)
    assert (element.uri, meta.uri) == ("http://example.com/c", "http://example.com/c")
    assert (element.source, meta.source) == ("src", "src")
    assert _translations(element) == {"title": {"lt": "Pastaba"}, "description": {"lt": "Aprašymas"}}
    assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)
    assert row.index is not None


@pytest.mark.django_db
def test_import_writes_no_metadata_row_for_a_comment():
    """The import writes the comment row and links the `Comment` to it, and writes no `Metadata` row."""
    dataset = _dataset(_name("comment-no-meta"))
    version = _import(
        dataset,
        _csv(
            _name("comment-no-meta"),
            rows=_with_comments(PERSON, _comment(ref="type", title="Pastaba", description="Aprašymas")),
        ),
    )

    [row] = _rows(version)
    [comment] = Comment.objects.filter(
        type=Comment.STRUCTURE, element_type=ContentType.objects.get_for_model(VersionElement), element_id=row.pk
    )
    assert _translations(row.current) == {"title": {"lt": "Pastaba"}, "description": {"lt": "Aprašymas"}}
    assert _legacy(version) == []
    assert not Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(Comment), object_id=comment.pk
    ).exists()


@pytest.mark.django_db
def test_import_writes_no_metadata_row_for_a_distribution_comment():
    dataset = _dataset(_name("comment-dist-no-meta"))
    version = _import(
        dataset,
        _csv(
            _name("comment-dist-no-meta"),
            rows=[
                {"resource": "r1", "type": "csv", "source": "http://example.com/r1.csv"},
                _comment(ref="resource-note", title="R"),
            ],
        ),
    )

    [row] = _rows(version)
    assert row.current.parent_element_type_id == _type_of(DistributionElement)
    assert _legacy(version) == []


@pytest.mark.django_db
def test_a_comment_is_under_the_element_above_it_and_keeps_the_kind_of_that_element():
    dataset = _dataset(_name("comment-parent"))
    version = _import(
        dataset,
        _csv(
            _name("comment-parent"),
            rows=[
                *_with_comments(PERSON, _comment(ref="model-note", title="M")),
                {"property": "name", "type": "string"},
                _comment(ref="property-note", title="P"),
            ],
        ),
    )

    model_row = VersionElement.objects.get(
        version=version, element_type=_type_of(ModelElement), current_id__isnull=False
    )
    property_row = next(
        row
        for row in VersionElement.objects.filter(version=version, element_type=_type_of(PropertyElement))
        if row.current.name == "name"
    )
    by_ref = {row.current.ref: row.current for row in _rows(version)}
    assert by_ref["model-note"].parent_uuid == model_row.uuid
    assert by_ref["model-note"].parent_element_type_id == _type_of(ModelElement)
    assert by_ref["property-note"].parent_uuid == property_row.uuid
    assert by_ref["property-note"].parent_element_type_id == _type_of(PropertyElement)


@pytest.mark.django_db
def test_a_comment_under_a_base_and_under_a_resource_has_their_kind():
    dataset = _dataset(_name("comment-kinds"))
    csv = _csv(
        _name("comment-kinds"),
        rows=[
            {"resource": "r1", "type": "csv", "source": "http://example.com/r1.csv"},
            _comment(ref="resource-note", title="R"),
            *_model(PERSON),
            {"base": PERSON, "ref": "id"},
            _comment(ref="base-note", title="B"),
            *_model("Child"),
        ],
    )
    version = _import(dataset, csv)

    by_ref = {row.current.ref: row.current for row in _rows(version)}
    base = VersionElement.objects.get(version=version, element_type=_type_of(BaseElement), current_id__isnull=False)
    resource = DistributionElement.objects.get(uuid=by_ref["resource-note"].parent_uuid)
    assert by_ref["base-note"].parent_uuid == base.uuid
    assert by_ref["base-note"].parent_element_type_id == _type_of(BaseElement)
    assert resource.uuid == by_ref["resource-note"].parent_uuid
    assert by_ref["resource-note"].parent_element_type_id == _type_of(DistributionElement)


@pytest.mark.django_db
def test_a_dataset_comment_is_stored_under_the_header_and_has_no_index():
    dataset = _dataset(_name("comment-dataset"))
    csv = _csv(_name("comment-dataset"), rows=[_comment(ref="about", title="D"), *_model(PERSON)])
    version = _import(dataset, csv)

    [row] = _rows(version)
    header = VersionElement.objects.get(version=version, element_type=_type_of(DatasetHeader), current_id__isnull=False)
    assert row.current.parent_uuid == header.uuid
    assert row.current.parent_element_type_id == _type_of(DatasetHeader)
    assert row.index is None
    assert row.current.ref == "about"


@pytest.mark.django_db
def test_a_comment_under_an_enum_is_dropped():
    dataset = _dataset(_name("comment-enum"))
    rows = [
        *_with_comments(PERSON, _comment(ref="kept", title="K")),
        {"property": "status", "type": "string"},
        {"type": "enum", "ref": "status", "prepare": "'ACTIVE'"},
        _comment(ref="dropped", title="X"),
    ]
    version = _import(dataset, _csv(_name("comment-enum"), rows=rows))

    assert [row.current.ref for row in _rows(version)] == ["kept"]
    assert [meta.ref for meta in _legacy(version)] == ["kept"]


@pytest.mark.django_db
def test_a_re_import_of_an_unchanged_manifest_keeps_the_uuid_of_every_comment():
    dataset = _dataset(_name("comment-identity"))
    csv = _csv(
        _name("comment-identity"),
        rows=[
            *_with_comments(PERSON, _comment(ref="first", title="1"), _comment(ref="second", title="2")),
            {"property": "name", "type": "string"},
            _comment(ref="third", title="3"),
        ],
    )
    version = _import(dataset, csv)
    before = {row.current.ref: row.uuid for row in _rows(version)}
    before_meta = {meta.ref: meta.uuid for meta in _legacy(version)}

    _import(dataset, csv, version)

    after = {row.current.ref: row.uuid for row in _rows(version)}
    assert after == before
    assert len(after) == 3
    assert {meta.ref: meta.uuid for meta in _legacy(version)} == before_meta
    model_row = VersionElement.objects.get(
        version=version, element_type=_type_of(ModelElement), current_id__isnull=False
    )
    assert before["first"] == comment_uuid(model_row.uuid, 1)
    assert before["second"] == comment_uuid(model_row.uuid, 2)


@pytest.mark.django_db
def test_a_comment_that_is_no_longer_in_the_import_is_removed_from_the_draft():
    dataset = _dataset(_name("comment-removed"))
    version = _import(
        dataset,
        _csv(_name("comment-removed"), rows=_with_comments(PERSON, _comment(ref="a"), _comment(ref="b"))),
    )
    assert _rows(version).count() == 2

    _import(dataset, _csv(_name("comment-removed"), rows=_with_comments(PERSON, _comment(ref="a"))), version)

    assert [row.current.ref for row in _rows(version)] == ["a"]
    assert [meta.ref for meta in _legacy(version)] == ["a"]


@pytest.mark.django_db
def test_a_comment_of_a_model_that_is_no_longer_in_the_import_is_removed_with_it():
    dataset = _dataset(_name("comment-model-removed"))
    version = _import(
        dataset,
        _csv(
            _name("comment-model-removed"),
            rows=[*_with_comments(PERSON, _comment(ref="gone")), *_with_comments("Other", _comment(ref="kept"))],
        ),
    )
    assert _rows(version).count() == 2

    _import(
        dataset,
        _csv(_name("comment-model-removed"), rows=_with_comments("Other", _comment(ref="kept"))),
        version,
    )

    assert [row.current.ref for row in _rows(version)] == ["kept"]


@pytest.mark.django_db
def test_a_comment_the_draft_removed_comes_back_as_its_parent_variation():
    dataset = _dataset(_name("comment-restore"))
    csv = _csv(_name("comment-restore"), rows=_with_comments(PERSON, _comment(ref="note", title="N"), id=PERSON_ID))
    version = _released(_import(dataset, csv))
    second = create_draft(dataset, version)
    _import(dataset, _csv(_name("comment-restore"), rows=_with_comments(PERSON, id=PERSON_ID)), second)
    removed = VersionElement.objects.get(version=second, element_type=_type_of(StructureComment))
    assert removed.current_id is None

    _import(dataset, csv, second)

    restored = VersionElement.objects.get(version=second, element_type=_type_of(StructureComment))
    assert restored.current_id == restored.previous_id is not None
    assert restored.uuid == removed.uuid


@pytest.mark.django_db
def test_a_dataset_comment_the_draft_removed_comes_back_as_its_parent_variation():
    """A dataset comment has no index, so its restore does not go through `edit_element`'s index (spec 6.3)."""
    dataset = _dataset(_name("comment-restore-dataset"))
    csv = _csv(_name("comment-restore-dataset"), rows=[_comment(ref="about", title="D")], id=DATASET_ID)
    version = _released(_import(dataset, csv))
    second = create_draft(dataset, version)
    _import(dataset, _csv(_name("comment-restore-dataset"), id=DATASET_ID), second)
    removed = VersionElement.objects.get(version=second, element_type=_type_of(StructureComment))
    assert removed.current_id is None

    _import(dataset, csv, second)

    restored = VersionElement.objects.get(version=second, element_type=_type_of(StructureComment))
    assert restored.current_id is not None and restored.current_id == restored.previous_id
    assert restored.index is None


@pytest.mark.django_db
def test_a_dataset_comment_goes_with_its_header_when_the_header_is_replaced():
    dataset = _dataset(_name("comment-header-replaced"))
    version = _released(_import(dataset, _csv(_name("comment-header-replaced"), rows=[_comment(ref="about")])))
    second = create_draft(dataset, version)

    _import(dataset, _csv(_name("comment-header-replaced")), second)

    assert not _rows(second).exists()


@pytest.mark.django_db
def test_editing_one_comment_forks_only_that_comment():
    dataset = _dataset(_name("comment-fork"))
    csv = _csv(
        _name("comment-fork"),
        rows=[*_with_comments(PERSON, _comment(ref="one"), _comment(ref="two"), id=PERSON_ID)],
    )
    version = _released(_import(dataset, csv))
    second = create_draft(dataset, version)
    model_before = VersionElement.objects.get(version=second, element_type=_type_of(ModelElement))
    target = next(row for row in _rows(second) if row.current.ref == "one")
    other_before = VersionElement.objects.get(version=second, uuid=comment_uuid(model_before.uuid, 2))

    edit_element(second, target.uuid, {"ref": "changed"})

    target.refresh_from_db()
    assert target.current.ref == "changed"
    assert target.previous.ref == "one"
    assert target.current_id != target.previous_id
    model_after = VersionElement.objects.get(version=second, element_type=_type_of(ModelElement))
    assert model_after.current_id == model_before.current_id
    assert model_after.kind is None
    other_after = VersionElement.objects.get(version=second, uuid=other_before.uuid)
    assert other_after.current_id == other_before.current_id


@pytest.mark.django_db
def test_render_writes_the_comments_of_each_element_after_the_element():
    dataset = _dataset(_name("comment-render"))
    version = _import(
        dataset,
        _csv(
            _name("comment-render"),
            rows=_with_comments(
                PERSON,
                _comment(ref="type", prepare='update(property: "id", type: "")', title="Pastaba", level="2"),
                _comment(ref="ref", title="Antra"),
            ),
        ),
    )

    doc = as_lt(render_manifest(version))

    model_path = f"{_name('comment-render')}/{PERSON}"
    comments = {key: value for key, value in doc["comment"].items() if key.startswith(model_path + "/#")}
    assert sorted(comments) == [f"{model_path}/#1", f"{model_path}/#2"]
    first, second = comments[f"{model_path}/#1"], comments[f"{model_path}/#2"]
    assert first["given"]["ref"] == "type"
    assert first["given"]["level"] == "2"
    assert first["given"]["title"] == "Pastaba"
    assert second["given"]["title"] == "Antra"
    assert first["index"] > doc["model"][model_path]["index"]
    assert first["parent"]["path"] == model_path
    stored = {row.uuid: row.index for row in _rows(version)}
    assert stored[first["given"]["id"]] == first["index"]
    assert stored[second["given"]["id"]] == second["index"]


@pytest.mark.django_db
def test_render_does_not_write_a_dataset_comment():
    dataset = _dataset(_name("comment-no-dataset"))
    version = _import(dataset, _csv(_name("comment-no-dataset"), rows=[_comment(ref="about", title="D")]))

    doc = as_lt(render_manifest(version))

    assert not doc.get("comment")
    assert [row.current.ref for row in _rows(version)] == ["about"]


@pytest.mark.django_db
def test_the_render_reads_the_comment_from_the_comment_row():
    dataset = _dataset(_name("comment-reader"))
    version = _import(dataset, _csv(_name("comment-reader"), rows=_with_comments(PERSON, _comment(ref="note"))))
    [row] = _rows(version)
    edit_element(version, row.uuid, {"ref": "code"})

    doc = as_lt(render_manifest(version))

    [path] = [key for key in doc["comment"] if key.endswith("/#1")]
    assert doc["comment"][path]["given"]["id"] == row.uuid
    assert doc["comment"][path]["given"]["ref"] == "code"


@pytest.mark.django_db
def test_backfill_gives_each_comment_its_row_with_its_content():
    dataset = _dataset(_name("comment-backfill"))
    version = _import(
        dataset,
        _csv(
            _name("comment-backfill"),
            rows=[
                *_with_comments(PERSON, _comment(ref="a", title="A", level="1", access="public", uri="http://e/a")),
                {"property": "name", "type": "string"},
                _comment(ref="b", description="B", prepare="x"),
            ],
        ),
    )
    imported = {row.uuid: _content(row) for row in _rows(version)}
    assert len(imported) == 2
    restore_legacy_metadata(version)
    _forget_comments()

    backfill.backfill_comments(django_apps, None)

    rows = list(_rows(version))
    assert {row.uuid: _content(row) for row in rows} == imported
    assert all((row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk) for row in rows)
    indexed = [row.index for row in rows]
    assert len(set(indexed)) == len(indexed)
    assert all(index is not None for index in indexed)


@pytest.mark.django_db
def test_backfill_gives_a_dataset_comment_no_index():
    dataset = _dataset(_name("comment-backfill-dataset"))
    version = _import(dataset, _csv(_name("comment-backfill-dataset"), rows=[_comment(ref="about", title="D")]))
    restore_legacy_metadata(version)
    _forget_comments()

    backfill.backfill_comments(django_apps, None)

    [row] = _rows(version)
    assert row.current.ref == "about"
    assert row.index is None


@pytest.mark.django_db
def test_backfill_shares_one_variation_between_versions_with_the_same_content():
    dataset = _dataset(_name("comment-shared-version"))
    csv = _csv(
        _name("comment-shared-version"),
        rows=_with_comments(PERSON, _comment(ref="same", title="S"), id=PERSON_ID),
    )
    version = _released(_import(dataset, csv))
    second = create_draft(dataset, version)
    _import(dataset, csv, second)
    restore_legacy_metadata(version)
    restore_legacy_metadata(second)
    _forget_comments()

    backfill.backfill_comments(django_apps, None)

    first_row, second_row = (_rows(v).get() for v in (version, second))
    assert first_row.current_id == second_row.current_id
    assert StructureComment.objects.count() == 1


@pytest.mark.django_db
def test_backfill_gives_the_comments_of_a_base_to_each_base_row_sharing_it():
    dataset = _dataset(_name("comment-backfill-base"))
    csv = _csv(
        _name("comment-backfill-base"),
        rows=[
            *_model(PERSON),
            {"base": PERSON, "ref": "id"},
            _comment(ref="base-note", title="B"),
            *_model("First"),
            *_model("Second"),
        ],
    )
    version = _import(dataset, csv)
    imported = {row.current.parent_uuid: _content(row) for row in _rows(version)}
    restore_legacy_metadata(version)
    _forget_comments()

    backfill.backfill_comments(django_apps, None)

    assert {row.current.parent_uuid: _content(row) for row in _rows(version)} == imported
    assert {row.current.parent_element_type_id for row in _rows(version)} == {_type_of(BaseElement)}


def test_the_comment_uuid_is_the_parent_and_the_position():
    assert comment_uuid("p", 1) == comment_uuid("p", 1)
    assert comment_uuid("p", 1) != comment_uuid("p", 2)
    assert comment_uuid("p", 1) != comment_uuid("q", 1)


def test_the_parent_fields_are_major_changes():
    assert kind_of({"parent_uuid": {"old": "a", "new": "b"}}) == ChangeKind.MAJOR
    assert kind_of({"parent_element_type_id": {"old": 1, "new": 2}}) == ChangeKind.MAJOR


@pytest.mark.django_db
def test_the_comment_of_each_version_is_linked_to_its_own_element_row():
    dataset = _dataset(_name("comment-link"))
    csv = _csv(_name("comment-link"), rows=_with_comments(PERSON, _comment(ref="note"), id=PERSON_ID))
    version = _released(_import(dataset, csv))
    second = create_draft(dataset, version)
    _import(dataset, csv, second)

    for draft in (version, second):
        [meta] = _legacy(draft)
        [comment] = Comment.objects.filter(pk=meta.object_id)
        [row] = _rows(draft)
        assert comment.element_type == ContentType.objects.get_for_model(VersionElement)
        assert comment.element_id == row.pk
        assert row.uuid == meta.uuid
    assert Comment.objects.filter(type=Comment.STRUCTURE).count() == 2
