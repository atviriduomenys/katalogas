"""The enum rows of a version: dual write, the list and its owner, the reader, the fork, the removal, the index and the
backfill (spec 6.2, 6.3, 6.5, 6.8 Phase 3, 6.9; task 29)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.helpers import as_lt
from vitrina.structure import ChangeKind, VersionStatus, views
from vitrina.structure.factories import VersionFactory
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import (
    DatasetHeader,
    Enum,
    EnumElement,
    EnumItem,
    EnumItemElement,
    Metadata,
    PropertyElement,
    Version,
    VersionElement,
)
from vitrina.structure.services import create_draft, edit_element, enum_uuid
from vitrina.users.factories import UserFactory

backfill = importlib.import_module("vitrina.structure.migrations.0039_enum_element_backfill")

ACTIVE = {
    "prepare": '"ACTIVE"',
    "title": "Aktyvus",
    "description": "Galioja",
    "source": "src",
    "level": "3",
    "status": "completed",
    "access": "public",
    "visibility": "public",
    "eli": "https://a.example/law",
    "uri": "dct:x",
}
INACTIVE = {"prepare": '"INACTIVE"', "title": "Neaktyvus"}
SMALL = {"prepare": '"SMALL"', "title": "Mažas"}


def _enum(name: str, *items: dict) -> list[dict]:
    """The rows of an enum list, as the table writes them: the first row names the list and gives its `enum` type."""
    first, *rest = items
    return [{"type": "enum", "ref": name, **first}, *rest]


def _property(name: str, **cells) -> dict:
    return {"property": name, "type": "string", **cells}


def _item_type() -> ContentType:
    return ContentType.objects.get_for_model(EnumItemElement)


def _list_type() -> ContentType:
    return ContentType.objects.get_for_model(EnumElement)


def _item_rows(version: Version):
    return VersionElement.objects.filter(version=version, element_type=_item_type(), current_id__isnull=False)


def _list_rows(version: Version):
    return VersionElement.objects.filter(version=version, element_type=_list_type(), current_id__isnull=False)


def _item_row(version: Version, prepare: str) -> VersionElement:
    """The item row of the item whose `prepare` cell is `prepare`, as the table writes it."""
    meta = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(EnumItem), metadata_version=version, prepare=prepare
    )
    return _item_rows(version).get(uuid=meta.uuid)


def _header_uuid(version: Version) -> str:
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    ).uuid


def _property_uuid(version: Version, name: str) -> str:
    """The element uuid of the property `name` of `version` (its element row, spec 6.2)."""
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(PropertyElement), current_id__isnull=False
    )
    return next(row.uuid for row in rows if row.current.name == name)


def _translations(element: EnumItemElement) -> dict[str, dict[str, str]]:
    rows = element.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


def _forget_enums() -> None:
    """Makes the enum rows look like old ones: none, as before the import wrote them."""
    VersionElement.objects.filter(element_type__in=[_item_type(), _list_type()]).delete()
    EnumItemElement.objects.all().delete()
    EnumElement.objects.all().delete()


def _released(version: Version) -> Version:
    Version.objects.filter(pk=version.pk).update(
        draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0
    )
    version.refresh_from_db()
    return version


def _current_id(version: Version, element_type: ContentType, uuid: str) -> int:
    return VersionElement.objects.get(version=version, element_type=element_type, uuid=uuid).current_id


def _copy_legacy_enums(version: Version, second: Version) -> None:
    """The legacy enum rows and their Metadata of `version`, again in `second`, with new pks as a second draft has them."""
    item_ct = ContentType.objects.get_for_model(EnumItem)
    for meta in Metadata.objects.filter(metadata_version=version).exclude(content_type=item_ct):
        meta.pk = None
        meta.metadata_version = second
        meta.save()
    for enum in Enum.objects.filter(metadata_version=version):
        copy = Enum.objects.create(
            name=enum.name, content_type_id=enum.content_type_id, object_id=enum.object_id, metadata_version=second
        )
        for item in EnumItem.objects.filter(enum=enum, metadata_version=version):
            copy_item = EnumItem.objects.create(enum=copy, metadata_version=second)
            for meta in Metadata.objects.filter(content_type=item_ct, object_id=item.pk, metadata_version=version):
                meta.pk = None
                meta.object_id = copy_item.pk
                meta.metadata_version = second
                meta.save()


@pytest.mark.django_db
def test_import_writes_one_metadata_row_and_one_item_row_with_the_same_content():
    dataset = _dataset(_name("enum-dual"))
    version = _import(dataset, _csv(_name("enum-dual"), rows=[*_enum("Status", ACTIVE), *_model("Person", title="A")]))

    meta = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(EnumItem), metadata_version=version, prepare='"ACTIVE"'
    )
    row = _item_row(version, '"ACTIVE"')
    element = row.current
    assert element.uuid == meta.uuid == row.uuid
    assert (element.name, element.uri, element.ref) == (meta.name, meta.uri, meta.ref) == ("Status", "dct:x", "Status")
    assert (
        (element.source, element.prepare, element.level_given)
        == (meta.source, meta.prepare, meta.level_given)
        == (
            "src",
            '"ACTIVE"',
            3,
        )
    )
    assert (element.status, element.access, element.visibility) == ("completed", "public", "public")
    assert (meta.access, meta.visibility, meta.status.codename) == (2, 3, "completed")
    assert (element.eli, meta.eli) == ("https://a.example/law", "https://a.example/law")
    assert _translations(element) == {"title": {"lt": "Aktyvus"}, "description": {"lt": "Galioja"}}
    assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)


@pytest.mark.django_db
def test_a_dataset_enum_is_one_list_named_by_its_name_and_owned_by_the_header():
    dataset = _dataset(_name("enum-list"))
    version = _import(dataset, _csv(_name("enum-list"), rows=[*_enum("Status", ACTIVE, INACTIVE)]))

    [row] = _list_rows(version)
    assert row.current.name == "Status"
    assert row.current.owner_uuid == _header_uuid(version)
    assert row.uuid == enum_uuid(_header_uuid(version), "Status")
    assert {item.current.enum_uuid for item in _item_rows(version)} == {row.uuid}
    assert _item_rows(version).count() == 2


@pytest.mark.django_db
def test_a_property_enum_is_owned_by_its_property_and_names_no_list():
    dataset = _dataset(_name("enum-prop"))
    version = _import(
        dataset,
        _csv(_name("enum-prop"), rows=[*_model("Person", title="A"), _property("size"), *_enum("", SMALL)]),
    )

    [row] = _list_rows(version)
    assert row.current.name == ""
    assert row.current.owner_uuid == _property_uuid(version, "size")
    assert row.uuid == enum_uuid(_property_uuid(version, "size"), "")
    assert {item.current.enum_uuid for item in _item_rows(version)} == {row.uuid}


@pytest.mark.django_db
def test_render_reads_the_item_content_from_the_item_row():
    """A change of the item row shows in the document, and the Metadata row is not read for it."""
    dataset = _dataset(_name("enum-reader"))
    version = _import(dataset, _csv(_name("enum-reader"), rows=[*_enum("Status", ACTIVE)]))
    edit_element(version, _item_row(version, '"ACTIVE"').uuid, {"title": {"lt": "Pakeistas"}})

    doc = as_lt(render_manifest(version))

    [path] = [key for key in doc["enum"] if key.endswith("/Status/'ACTIVE'")]
    assert doc["enum"][path]["given"]["title"] == "Pakeistas"
    meta = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(EnumItem), metadata_version=version, prepare='"ACTIVE"'
    )
    assert meta.title == "Aktyvus"


@pytest.mark.django_db
def test_editing_one_item_forks_only_that_item_not_its_list_or_its_siblings():
    dataset = _dataset(_name("enum-fork"))
    version = _import(dataset, _csv(_name("enum-fork"), rows=[*_enum("Status", ACTIVE, INACTIVE)]))
    _released(version)
    draft = create_draft(dataset, version)
    [list_row] = _list_rows(version)
    active = _item_row(version, '"ACTIVE"').uuid
    inactive = _item_row(version, '"INACTIVE"').uuid
    before = {
        "list": _current_id(version, _list_type(), list_row.uuid),
        "active": _current_id(version, _item_type(), active),
        "inactive": _current_id(version, _item_type(), inactive),
    }
    assert _current_id(draft, _list_type(), list_row.uuid) == before["list"]

    edit_element(draft, active, {"title": {"lt": "Naujas"}})

    assert _current_id(draft, _item_type(), active) != before["active"]
    assert _current_id(version, _item_type(), active) == before["active"]
    assert _current_id(draft, _list_type(), list_row.uuid) == before["list"]
    assert _current_id(draft, _item_type(), inactive) == before["inactive"]


@pytest.mark.django_db
def test_an_item_that_is_no_longer_in_the_import_is_removed_from_the_draft():
    dataset = _dataset(_name("enum-removed"))
    version = _import(dataset, _csv(_name("enum-removed"), rows=[*_enum("Status", ACTIVE, INACTIVE)]))
    assert {row.current.prepare for row in _item_rows(version)} == {'"ACTIVE"', '"INACTIVE"'}

    _import(dataset, _csv(_name("enum-removed"), rows=[*_enum("Status", ACTIVE)]), version)

    assert {row.current.prepare for row in _item_rows(version)} == {'"ACTIVE"'}
    assert Metadata.objects.filter(metadata_version=version, prepare='"INACTIVE"').exists() is False


@pytest.mark.django_db
def test_a_list_that_is_no_longer_in_the_import_is_removed_with_its_items():
    dataset = _dataset(_name("enum-list-removed"))
    version = _import(
        dataset,
        _csv(_name("enum-list-removed"), rows=[*_enum("Status", ACTIVE), *_enum("Size", SMALL)]),
    )
    assert {row.current.name for row in _list_rows(version)} == {"Status", "Size"}

    _import(dataset, _csv(_name("enum-list-removed"), rows=[*_enum("Status", ACTIVE)]), version)

    assert {row.current.name for row in _list_rows(version)} == {"Status"}
    assert {row.current.prepare for row in _item_rows(version)} == {'"ACTIVE"'}


@pytest.mark.django_db
def test_enums_of_a_property_that_is_no_longer_in_the_import_are_removed_with_it():
    dataset = _dataset(_name("enum-prop-removed"))
    version = _import(
        dataset,
        _csv(
            _name("enum-prop-removed"),
            rows=[
                *_model("Person", title="A"),
                _property("size"),
                *_enum("", SMALL),
                _property("color"),
                *_enum("", ACTIVE),
            ],
        ),
    )
    size = _property_uuid(version, "size")
    assert {row.current.owner_uuid for row in _list_rows(version)} == {size, _property_uuid(version, "color")}

    _import(
        dataset,
        _csv(_name("enum-prop-removed"), rows=[*_model("Person", title="A"), _property("color"), *_enum("", ACTIVE)]),
        version,
    )

    assert {row.current.owner_uuid for row in _list_rows(version)} == {_property_uuid(version, "color")}
    assert {row.current.prepare for row in _item_rows(version)} == {'"ACTIVE"'}


@pytest.mark.django_db
def test_the_index_of_an_item_is_unique_in_the_version_and_is_the_document_index():
    dataset = _dataset(_name("enum-index"))
    version = _import(
        dataset,
        _csv(
            _name("enum-index"),
            prefixes=2,
            rows=[
                *_enum("Status", ACTIVE, INACTIVE),
                *_model("Person", title="A"),
                _property("size"),
                *_enum("", SMALL),
                *_model("Place", title="V"),
            ],
        ),
    )
    stored = [row.index for row in VersionElement.objects.filter(version=version, current_id__isnull=False)]
    stored = [index for index in stored if index is not None]
    assert len(set(stored)) == len(stored)

    doc = as_lt(render_manifest(version))

    small = _item_row(version, '"SMALL"')
    [path] = [key for key in doc["enum"] if key.endswith("/Person/size/'SMALL'")]
    assert small.index == doc["enum"][path]["index"]
    assert all(row.index is None for row in _list_rows(version))


@pytest.mark.django_db
def test_backfill_gives_the_list_and_item_rows_their_content_and_a_unique_index():
    dataset = _dataset(_name("enum-backfill"))
    version = _import(
        dataset,
        _csv(
            _name("enum-backfill"),
            prefixes=2,
            rows=[
                *_enum("Status", ACTIVE, INACTIVE),
                *_model("Person", title="A"),
                _property("size"),
                *_enum("", SMALL),
            ],
        ),
    )

    def content(row: VersionElement) -> tuple:
        element = row.current
        if row.element_type_id == _list_type().pk:
            return (element.name, element.owner_uuid)
        return (
            element.name,
            element.uri,
            element.enum_uuid,
            element.ref,
            element.source,
            element.prepare,
            element.level_given,
            element.status,
            element.access,
            element.visibility,
            element.eli,
            _translations(element),
        )

    rows = [*_list_rows(version), *_item_rows(version)]
    imported = {row.uuid: content(row) for row in rows}
    _forget_enums()

    backfill.backfill_enums(django_apps, None)

    rows = [*_list_rows(version), *_item_rows(version)]
    assert {row.uuid: content(row) for row in rows} == imported
    assert all((row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk) for row in rows)
    assert all(row.index is None for row in _list_rows(version))
    own = list(VersionElement.objects.filter(version=version, current_id__isnull=False).exclude(index=None))
    assert len({row.index for row in own}) == len(own)
    other = [row.index for row in own if row.element_type_id not in (_item_type().pk, _list_type().pk)]
    assert min(row.index for row in _item_rows(version)) > max(other)


@pytest.mark.django_db
def test_backfill_shares_one_variation_between_versions_with_the_same_content():
    dataset = _dataset(_name("enum-shared"))
    version = _import(dataset, _csv(_name("enum-shared"), rows=[*_enum("Status", ACTIVE)]))
    second = VersionFactory(
        dataset=dataset,
        parent=version,
        draft=True,
        status=VersionStatus.DRAFT,
        major=version.major,
        minor=version.minor,
        patch=version.patch,
    )
    _copy_legacy_enums(version, second)
    _forget_enums()

    backfill.backfill_enums(django_apps, None)

    uuid = _item_row(version, '"ACTIVE"').uuid
    assert _item_row(version, '"ACTIVE"').current_id == _item_row(second, '"ACTIVE"').current_id
    assert EnumItemElement.objects.filter(uuid=uuid).count() == 1
    assert EnumElement.objects.count() == 1


@pytest.mark.django_db
def test_backfill_gives_no_row_to_an_enum_whose_owner_has_no_row_in_the_version():
    dataset = _dataset(_name("enum-orphan"))
    version = _import(
        dataset,
        _csv(_name("enum-orphan"), rows=[*_model("Person", title="A"), _property("size"), *_enum("", SMALL)]),
    )
    VersionElement.objects.filter(version=version, uuid=_property_uuid(version, "size")).delete()
    _forget_enums()

    backfill.backfill_enums(django_apps, None)

    assert not _list_rows(version).exists()
    assert not _item_rows(version).exists()


@pytest.mark.django_db
def test_the_header_is_the_owner_of_the_dataset_enum_and_resolves_in_the_document():
    """An enum a property refers to by name is in the document under the dataset, as before (spec 6.5)."""
    dataset = _dataset(_name("enum-ref"))
    version = _import(
        dataset,
        _csv(
            _name("enum-ref"),
            rows=[
                *_enum("Status", ACTIVE),
                *_model("Person", title="A"),
                _property("status", ref="Status"),
            ],
        ),
    )

    doc = as_lt(render_manifest(version))

    header = VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    ).current
    assert doc["property"][f"{header.name}/Person/status"]["given"]["ref"] == "Status"
    assert f"{header.name}/Status/'ACTIVE'" in doc["enum"]


def _enum_property_rows(name: str, *items: dict) -> list[dict]:
    """A model `Person` with the property `name` and its enum items, so the enum is the property's."""
    return [*_model("Person", title="A"), _property(name), *_enum("", *items)]


@pytest.mark.django_db
def test_enum_item_create_writes_the_list_and_item_rows_beside_the_metadata_row(app: DjangoTestApp):
    """Guard: the UI add writes the item row and its list row in the draft at the start (D-012)."""
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-enum-create")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_enum_property_rows("kind", ACTIVE)))

    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, "Person", "kind"])).forms["enum-form"]
    form["value"] = '"NEW"'
    form["source"] = "NEW"
    form["access"] = 3
    form["title"] = "Naujas"
    form["description"] = "Aprašymas"
    form.submit()

    meta = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(EnumItem), metadata_version=version, prepare='"NEW"'
    )
    row = _item_rows(version).get(uuid=meta.uuid)
    element = row.current
    [list_row] = [r for r in _list_rows(version) if r.uuid == enum_uuid(_property_uuid(version, "kind"), "")]
    assert element.enum_uuid == list_row.uuid
    assert (element.source, element.prepare) == (meta.source, meta.prepare) == ("NEW", '"NEW"')
    assert (element.access, meta.access) == ("open", 3)
    assert element.visibility == "" and element.status == meta.status.codename
    assert _translations(element) == {"title": {"lt": "Naujas"}, "description": {"lt": "Aprašymas"}}
    assert (row.previous_id, row.kind, row.origin_id) == (None, ChangeKind.MINOR, version.pk)


@pytest.mark.django_db
def test_enum_item_create_is_one_transaction_with_its_element_rows(app: DjangoTestApp, monkeypatch):
    """Guard: a failure after the item row leaves no item row, as the request is one transaction (django-reversion middleware)."""
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-enum-atomic")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_enum_property_rows("kind", ACTIVE)))
    real = views.add_inline_enum_item

    def fail_after_the_row(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("after the element row")

    monkeypatch.setattr(views, "add_inline_enum_item", fail_after_the_row)
    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, "Person", "kind"])).forms["enum-form"]
    form["value"] = '"NEW"'
    with pytest.raises(RuntimeError, match="after the element row"):
        form.submit()

    assert not Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(EnumItem), metadata_version=version, prepare='"NEW"'
    ).exists()
    assert _item_rows(version).count() == 1  # the item of the import only


@pytest.mark.django_db
def test_enum_item_update_writes_the_item_row_and_forks_only_that_item(app: DjangoTestApp):
    """Guard: the UI change writes the item row, and forks the item only, not its list or its siblings (D-013)."""
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-enum-update")
    dataset = _dataset(slug)
    rows = _csv(slug, rows=_enum_property_rows("kind", ACTIVE, INACTIVE))
    released = _released(_import(dataset, rows))
    draft = create_draft(dataset, released)
    _import(dataset, rows, draft)  # the draft's legacy rows: the update view reads them
    [list_row] = _list_rows(draft)
    active = _item_row(draft, '"ACTIVE"').uuid
    inactive = _item_row(draft, '"INACTIVE"').uuid
    before = {
        "list": _current_id(released, _list_type(), list_row.uuid),
        "active": _current_id(released, _item_type(), active),
        "inactive": _current_id(released, _item_type(), inactive),
    }

    form = app.get(reverse("enum-update", args=[dataset.pk, draft.pk, "Person", "kind", active])).forms["enum-form"]
    form["title"] = "Pakeistas"
    form.submit()

    meta = Metadata.objects.get(uuid=active, metadata_version=draft)
    row = _item_rows(draft).get(uuid=active)
    assert _translations(row.current)["title"] == {"lt": "Pakeistas"} == {"lt": meta.title}
    assert (row.current.prepare, row.current.access) == (meta.prepare, "public")
    assert row.kind == ChangeKind.PATCH and "title" in row.change
    assert _current_id(draft, _item_type(), active) != before["active"]
    assert _current_id(released, _item_type(), active) == before["active"]
    assert _current_id(draft, _item_type(), inactive) == before["inactive"]
    assert _current_id(draft, _list_type(), list_row.uuid) == before["list"]
