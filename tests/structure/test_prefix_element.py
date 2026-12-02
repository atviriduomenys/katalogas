"""The prefix rows of a version: dual write, owner, index, reader, removal, backfill (spec 6.2, 6.5, 6.9; task 32)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.helpers import as_lt, restore_legacy_metadata
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import DatasetHeader, Metadata, Prefix, PrefixElement, Version, VersionElement
from vitrina.structure.services import _prefixes_to_tabular, create_draft, edit_element

backfill = importlib.import_module("vitrina.structure.migrations.0045_prefix_element_backfill")

PREFIX_ID = "5c1e0a8e-2222-4a6b-8f7a-000000000001"
# The dataset row's id: the uuid of the header, which a dataset prefix names as its owner (spec 6.2).
DATASET_ID = "5c1e0a8e-2222-4a6b-8f7a-000000000003"

DATASET_PREFIX = {
    "id": PREFIX_ID,
    "type": "prefix",
    "ref": "dp",
    "uri": "http://example.com/dp/",
    "title": "Dataset prefix",
    "description": "Aprašymas",
}


def _file(slug: str, **kwargs) -> str:
    """The CSV of the dataset `slug`, with the dataset row's id, so a second import has the same header uuid."""
    return _csv(_name(slug), id=DATASET_ID, **kwargs)


def _prefix_type() -> ContentType:
    return ContentType.objects.get_for_model(PrefixElement)


def _rows(version: Version):
    return VersionElement.objects.filter(version=version, element_type=_prefix_type(), current_id__isnull=False)


def _by_name(version: Version) -> dict[str, VersionElement]:
    return {row.current.name: row for row in _rows(version)}


def _legacy(version: Version) -> list[Metadata]:
    return list(
        Metadata.objects.filter(content_type=ContentType.objects.get_for_model(Prefix), metadata_version=version)
    )


def _header_uuid(version: Version) -> str:
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    ).uuid


def _translations(element: PrefixElement) -> dict[str, dict[str, str]]:
    rows = element.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


def _forget_prefixes() -> None:
    """Makes the prefix rows look like old ones: none, as before the import wrote them."""
    VersionElement.objects.filter(element_type=_prefix_type()).delete()
    PrefixElement.objects.all().delete()


def _released(version: Version, number: tuple[int, int, int] = (1, 0, 0)) -> Version:
    major, minor, patch = number
    Version.objects.filter(pk=version.pk).update(draft=False, major=major, minor=minor, patch=patch)
    version.refresh_from_db()
    return version


@pytest.mark.django_db
def test_import_writes_one_prefix_row_with_the_element_key_and_no_metadata_row():
    dataset = _dataset(_name("prefix-dual"))
    version = _import(dataset, _file("prefix-dual", rows=[DATASET_PREFIX]))

    assert _legacy(version) == []
    legacy = {prefix.name: prefix for prefix in Prefix.objects.filter(metadata_version=version)}
    rows = _by_name(version)
    assert set(legacy) == set(rows) == {"p0", "dp"}

    for name, prefix in legacy.items():
        row = rows[name]
        element = row.current
        assert prefix.element_uuid == row.uuid
        assert (element.name, element.uri) == (prefix.name, prefix.uri)
        assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)
        assert row.index is not None

    dataset_prefix = rows["dp"].current
    assert dataset_prefix.ref == "dp"
    assert dataset_prefix.owner_uuid == _header_uuid(version)
    assert _translations(dataset_prefix) == {
        "title": {"lt": "Dataset prefix"},
        "description": {"lt": "Aprašymas"},
    }
    assert rows["p0"].current.owner_uuid == ""


@pytest.mark.django_db
def test_a_re_import_keeps_the_prefix_pk_and_element_uuid_and_writes_no_metadata_row():
    dataset = _dataset(_name("prefix-reimport"))
    csv = _file("prefix-reimport", rows=[DATASET_PREFIX])
    version = _import(dataset, csv)
    before = {
        prefix.name: (prefix.pk, prefix.element_uuid) for prefix in Prefix.objects.filter(metadata_version=version)
    }
    assert before["dp"][1] == PREFIX_ID

    _import(dataset, csv, version)

    after = {
        prefix.name: (prefix.pk, prefix.element_uuid) for prefix in Prefix.objects.filter(metadata_version=version)
    }
    assert after == before
    assert _legacy(version) == []


@pytest.mark.django_db
def test_a_removed_prefix_loses_its_legacy_row_and_the_kept_one_keeps_its_pk():
    dataset = _dataset(_name("prefix-stale-key"))
    version = _import(dataset, _file("prefix-stale-key", prefixes=1, rows=[DATASET_PREFIX]))
    kept = Prefix.objects.get(metadata_version=version, name="p0")

    _import(dataset, _file("prefix-stale-key", prefixes=1, rows=[]), version)

    assert not Prefix.objects.filter(metadata_version=version, name="dp").exists()
    assert Prefix.objects.get(metadata_version=version, name="p0").pk == kept.pk


@pytest.mark.django_db
def test_prefix_indexes_are_unique_in_the_version_and_match_the_document():
    dataset = _dataset(_name("prefix-index"))
    version = _import(dataset, _file("prefix-index", prefixes=2, rows=[DATASET_PREFIX, *_model("Person")]))

    doc = as_lt(render_manifest(version))

    own = list(VersionElement.objects.filter(version=version, current_id__isnull=False).exclude(index=None))
    assert len({row.index for row in own}) == len(own)
    stored = {name: row.index for name, row in _by_name(version).items()}
    assert stored == {
        "p0": doc["prefix"]["p0"]["index"],
        "p1": doc["prefix"]["p1"]["index"],
        "dp": doc["prefix"][f"{_name('prefix-index')}/dp"]["index"],
    }


@pytest.mark.django_db
def test_a_prefix_that_is_no_longer_in_the_import_is_removed_from_the_draft():
    dataset = _dataset(_name("prefix-removed"))
    version = _import(dataset, _file("prefix-removed", prefixes=0, rows=[DATASET_PREFIX]))
    assert set(_by_name(version)) == {"dp"}

    _import(dataset, _file("prefix-removed", prefixes=0, rows=[]), version)

    assert not _rows(version).exists()
    assert not Prefix.objects.filter(metadata_version=version, name="dp").exists()


@pytest.mark.django_db
def test_a_changed_uri_is_a_major_change_and_a_changed_title_is_a_patch():
    dataset = _dataset(_name("prefix-change"))
    version = _import(dataset, _file("prefix-change", prefixes=0, rows=[DATASET_PREFIX]))
    _released(version)

    second = create_draft(dataset, version)
    _import(
        dataset,
        _file("prefix-change", prefixes=0, rows=[{**DATASET_PREFIX, "uri": "http://example.com/new/"}]),
        second,
    )
    row = VersionElement.objects.get(version=second, uuid=PREFIX_ID)
    assert row.kind == "MAJOR"
    assert row.origin_id == second.pk
    assert row.change == {"uri": {"old": "http://example.com/dp/", "new": "http://example.com/new/"}}

    _released(second, (2, 0, 0))
    third = create_draft(dataset, second)
    _import(
        dataset,
        _file("prefix-change", prefixes=0, rows=[{**DATASET_PREFIX, "uri": "http://example.com/new/", "title": "T"}]),
        third,
    )
    row = VersionElement.objects.get(version=third, uuid=PREFIX_ID)
    assert row.kind == "PATCH"
    assert row.origin_id == second.pk
    assert set(row.change) == {"title"}


@pytest.mark.django_db
def test_render_reads_the_prefix_from_the_prefix_row():
    """The prefix comes from `PrefixElement`: a change there shows, and the Metadata row is not read for it."""
    dataset = _dataset(_name("prefix-reader"))
    version = _import(dataset, _file("prefix-reader", prefixes=0, rows=[DATASET_PREFIX]))
    edit_element(version, PREFIX_ID, {"uri": "http://example.com/other/"})

    doc = as_lt(render_manifest(version))

    entry = doc["prefix"][f"{_name('prefix-reader')}/dp"]
    assert entry["given"] == {
        "id": PREFIX_ID,
        "uri": "http://example.com/other/",
        "title": "Dataset prefix",
        "description": "Aprašymas",
    }
    assert not Metadata.objects.filter(uuid=PREFIX_ID, metadata_version=version).exists()


@pytest.mark.django_db
def test_a_property_with_a_prefix_keeps_the_prefix_in_the_document():
    """A property whose uri names a prefix (`p0:name`) keeps that name, and the prefix is in the document."""
    dataset = _dataset(_name("prefix-property"))
    prop = {"property": "name", "type": "string", "uri": "p0:name"}
    version = _import(dataset, _file("prefix-property", rows=[*_model("Person"), prop]))

    doc = as_lt(render_manifest(version))

    [path] = [key for key in doc["property"] if key.endswith("/Person/name")]
    assert doc["property"][path]["given"]["uri"] == "p0:name"
    assert doc["prefix"]["p0"]["given"]["uri"] == "http://example.com/p0/"


@pytest.mark.django_db
def test_backfill_gives_the_prefix_its_content_and_a_unique_index():
    dataset = _dataset(_name("prefix-backfill"))
    version = _import(dataset, _file("prefix-backfill", prefixes=2, rows=[DATASET_PREFIX, *_model("Person")]))

    def content(row: VersionElement) -> tuple:
        element = row.current
        return (
            element.name,
            element.uri,
            element.owner_uuid,
            element.ref,
            element.source,
            element.status,
            element.level_given,
            _translations(element),
        )

    imported = {row.uuid: content(row) for row in _rows(version)}
    assert len(imported) == 3
    restore_legacy_metadata(version)
    _forget_prefixes()

    backfill.backfill_prefixes(django_apps, None)

    rows = list(_rows(version))
    assert {row.uuid: content(row) for row in rows} == imported
    assert all((row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk) for row in rows)
    own = list(VersionElement.objects.filter(version=version, current_id__isnull=False).exclude(index=None))
    assert len({row.index for row in own}) == len(own)


@pytest.mark.django_db
def test_backfill_shares_one_variation_between_versions_with_the_same_content():
    """Two drafts of one file, with the same uuid (the file's `id` cell), have the same prefix variation."""
    dataset = _dataset(_name("prefix-shared"))
    csv = _file("prefix-shared", prefixes=0, rows=[DATASET_PREFIX])
    version = _import(dataset, csv)
    _released(version)
    second = create_draft(dataset, version)
    _import(dataset, csv, second)
    restore_legacy_metadata(version)
    restore_legacy_metadata(second)
    _forget_prefixes()

    backfill.backfill_prefixes(django_apps, None)

    first_row, second_row = (_rows(v).get(uuid=PREFIX_ID) for v in (version, second))
    assert first_row.current_id == second_row.current_id
    assert PrefixElement.objects.filter(uuid=PREFIX_ID).count() == 1


@pytest.mark.django_db
def test_backfill_gives_no_row_to_a_dataset_prefix_whose_header_has_no_row_in_the_version():
    dataset = _dataset(_name("prefix-orphan"))
    version = _import(dataset, _file("prefix-orphan", prefixes=0, rows=[DATASET_PREFIX]))
    VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader)
    ).delete()
    restore_legacy_metadata(version)
    _forget_prefixes()

    backfill.backfill_prefixes(django_apps, None)

    assert not _rows(version).exists()


@pytest.mark.django_db
def test_backfill_gives_a_legacy_prefix_the_uuid_of_its_metadata_row_in_its_version():
    backfill = importlib.import_module("vitrina.structure.migrations.0065_prefix_element_uuid_backfill")
    dataset = _dataset(_name("prefix-key-backfill"))
    version = _import(dataset, _file("prefix-key-backfill", prefixes=0, rows=[DATASET_PREFIX]))
    other = create_draft(dataset, _released(version))
    prefix_type = ContentType.objects.get_for_model(Prefix)

    def legacy(*rows: tuple[str, Version]) -> Prefix:
        prefix = Prefix.objects.create(name="x", uri="http://example.com/x/", metadata_version=version)
        for uuid_, meta_version in rows:
            Metadata.objects.create(
                dataset=dataset,
                uuid=uuid_,
                content_type=prefix_type,
                object_id=prefix.pk,
                metadata_version=meta_version,
                version=1,
            )
        return prefix

    with_row = legacy(("uuid-a", version))
    other_version_only = legacy(("uuid-b", other))
    first_of_two = legacy(("uuid-c1", version), ("uuid-c2", version))
    none = Prefix.objects.create(name="none", uri="", metadata_version=version)

    backfill.backfill_element_uuid(django_apps, None)

    assert Prefix.objects.get(pk=with_row.pk).element_uuid == "uuid-a"
    assert Prefix.objects.get(pk=other_version_only.pk).element_uuid == ""
    assert Prefix.objects.get(pk=first_of_two.pk).element_uuid == "uuid-c1"
    assert Prefix.objects.get(pk=none.pk).element_uuid == ""
    assert Metadata.objects.filter(content_type=prefix_type).count() == 4


@pytest.mark.django_db
def test_the_prefix_reader_yields_no_row_for_a_dataset_with_no_header_row():
    dataset = _dataset(_name("prefix-reader-orphan"))
    version = _import(dataset, _file("prefix-reader-orphan", prefixes=0, rows=[DATASET_PREFIX]))
    VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader)
    ).delete()

    assert list(_prefixes_to_tabular(dataset, separator=True, version=version)) == []


@pytest.mark.django_db
def test_the_structure_prefixes_are_read_from_the_latest_version_when_no_version_is_given():
    dataset = _dataset(_name("prefix-reader-latest"))
    version = _import(dataset, _file("prefix-reader-latest", prefixes=1, rows=[]))

    rows = list(_prefixes_to_tabular(dataset.current_structure, version=None))

    assert [row["ref"] for row in rows] == ["p0"]
    assert rows == list(_prefixes_to_tabular(dataset.current_structure, version=version))
