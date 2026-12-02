"""The base row of a model: dual write, the owner, the base shared by models, the reader, the removal, the index and the
backfill (spec 6.2, 6.5, 6.8 Phase 3, 6.9; task 31)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.helpers import as_lt, restore_legacy_metadata
from django.urls import reverse
from django_webtest import DjangoTestApp
from vitrina.users.factories import UserFactory
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import (
    Base,
    BaseElement,
    Metadata,
    Model,
    ModelElement,
    Property,
    PropertyElement,
    Version,
    VersionElement,
)
from vitrina.structure.services import base_element_uuid, create_draft, datasets_to_tabular, edit_element

backfill = importlib.import_module("vitrina.structure.migrations.0043_base_element_backfill")

PERSON_ID = "5c1e0a8e-1111-4a6b-8f7a-000000000001"
CHILD_ID = "5c1e0a8e-1111-4a6b-8f7a-000000000002"
BASE_ID = "5c1e0a8e-1111-4a6b-8f7a-000000000003"

BASE = {
    "ref": "id",
    "level": "2",
    "access": "public",
    "title": "Bazė",
    "description": "Aprašymas",
    "uri": "http://example.com/base",
    "source": "src",
}


def _base(name: str, **cells) -> dict:
    """A base row, as the table writes it: it applies to the models after it, until a `/` row."""
    return {"base": name, **cells}


def _child(name: str, base: str = "Person", **cells) -> list[dict]:
    """A base row for `base`, then the model `name`, so the model takes that base."""
    return [_base(base, **{**BASE, **cells}), *_model(name, title=name)]


def _base_type() -> ContentType:
    return ContentType.objects.get_for_model(BaseElement)


def _rows(version: Version):
    return VersionElement.objects.filter(version=version, element_type=_base_type(), current_id__isnull=False)


def _model_rows(version: Version):
    return VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(ModelElement), current_id__isnull=False
    )


def _model_uuid(version: Version, dataset_name: str, name: str) -> str:
    [row] = [row for row in _model_rows(version) if row.current.name == f"{dataset_name}/{name}"]
    return row.uuid


def _base_of(version: Version, model_uuid: str) -> VersionElement:
    [row] = [row for row in _rows(version) if row.current.model_uuid == model_uuid]
    return row


def _legacy_base(version: Version) -> Metadata:
    return Metadata.objects.get(content_type=ContentType.objects.get_for_model(Base), metadata_version=version)


def _translations(element: BaseElement) -> dict[str, dict[str, str]]:
    rows = element.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


def _forget_bases() -> None:
    """Makes the base rows look like old ones: none, as before the import wrote them."""
    VersionElement.objects.filter(element_type=_base_type()).delete()
    BaseElement.objects.all().delete()


def _released(version: Version) -> Version:
    Version.objects.filter(pk=version.pk).update(draft=False, major=1, minor=0, patch=0)
    version.refresh_from_db()
    return version


@pytest.mark.django_db
def test_import_writes_one_metadata_row_and_one_base_row_with_the_same_content():
    dataset = _dataset(_name("base-dual"))
    version = _import(dataset, _csv(_name("base-dual"), rows=[*_model("Person"), *_child("Child")]))

    meta = _legacy_base(version)
    [row] = _rows(version)
    element = row.current
    assert element.uuid == meta.uuid == row.uuid
    assert (element.name, element.ref, element.uri) == (meta.name, meta.ref, meta.uri)
    assert (element.name, element.ref, element.uri) == (f"{_name('base-dual')}/Person", "id", "http://example.com/base")
    assert (element.level_given, meta.level_given) == (2, 2)
    assert (element.access, meta.access) == ("public", 2)
    assert (element.source, meta.source, element.prepare) == ("src", "src", "")
    assert _translations(element) == {"title": {"lt": "Bazė"}, "description": {"lt": "Aprašymas"}}
    assert element.model_uuid == _model_uuid(version, _name("base-dual"), "Child")
    assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)
    assert row.index is not None


@pytest.mark.django_db
def test_a_model_with_no_base_or_a_base_end_row_has_no_base_row():
    dataset = _dataset(_name("base-none"))
    version = _import(
        dataset,
        _csv(_name("base-none"), rows=[*_model("Person"), *_child("Child"), _base("/"), *_model("Place")]),
    )

    [row] = _rows(version)
    assert row.current.model_uuid == _model_uuid(version, _name("base-none"), "Child")
    assert _model_uuid(version, _name("base-none"), "Place") not in {r.current.model_uuid for r in _rows(version)}


@pytest.mark.django_db
def test_models_after_one_base_row_share_the_base_and_each_owns_a_base_row():
    dataset = _dataset(_name("base-shared"))
    version = _import(
        dataset,
        _csv(_name("base-shared"), rows=[*_model("Person"), *_child("First"), *_model("Second")]),
    )

    legacy_uuid = _legacy_base(version).uuid
    holder = _rows(version).get(uuid=legacy_uuid)
    assert holder.current.model_uuid == _model_uuid(version, _name("base-shared"), "First")
    other = _base_of(version, _model_uuid(version, _name("base-shared"), "Second"))
    assert other.uuid == base_element_uuid(other.current.model_uuid, legacy_uuid)
    assert holder.current.name == other.current.name

    doc = as_lt(render_manifest(version))

    [path] = [key for key in doc["base"] if key.endswith("/Person")]
    assert doc["base"][path]["given"]["id"] == holder.uuid
    assert [key for key in doc["base"]] == [path]
    assert doc["model"][f"{_name('base-shared')}/First"]["base"] == path
    assert doc["model"][f"{_name('base-shared')}/Second"]["base"] == path
    holder.refresh_from_db()
    other.refresh_from_db()
    assert doc["base"][path]["index"] == holder.index
    assert other.index is None


@pytest.mark.django_db
def test_a_base_that_is_no_longer_in_the_import_is_removed_from_the_draft():
    dataset = _dataset(_name("base-removed"))
    version = _import(dataset, _csv(_name("base-removed"), rows=[*_model("Person"), *_child("Child")]))
    assert _rows(version).count() == 1

    _import(dataset, _csv(_name("base-removed"), rows=[*_model("Person"), *_model("Child")]), version)

    assert not _rows(version).exists()
    assert not Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(Base), metadata_version=version
    ).exists()


@pytest.mark.django_db
def test_a_base_that_changes_its_model_replaces_its_row():
    dataset = _dataset(_name("base-changed"))
    version = _import(
        dataset,
        _csv(_name("base-changed"), rows=[*_model("Person"), *_model("Place"), *_child("Child")]),
    )
    [before] = _rows(version)

    _import(
        dataset,
        _csv(_name("base-changed"), rows=[*_model("Person"), *_model("Place"), *_child("Child", base="Place")]),
        version,
    )

    [after] = _rows(version)
    assert after.current.name == f"{_name('base-changed')}/Place"
    assert after.uuid != before.uuid
    assert after.current.model_uuid == before.current.model_uuid


@pytest.mark.django_db
def test_a_model_that_is_no_longer_in_the_import_takes_its_base_row_with_it():
    dataset = _dataset(_name("base-model-removed"))
    version = _import(dataset, _csv(_name("base-model-removed"), rows=[*_model("Person"), *_child("Child")]))
    assert _rows(version).count() == 1

    _import(dataset, _csv(_name("base-model-removed"), rows=[*_model("Person"), *_child("Other")]), version)

    [row] = _rows(version)
    assert row.current.model_uuid == _model_uuid(version, _name("base-model-removed"), "Other")


@pytest.mark.django_db
def test_render_reads_the_base_from_the_base_row():
    """The base comes from `BaseElement`: a change there shows, and the Metadata row is not read for it."""
    dataset = _dataset(_name("base-reader"))
    version = _import(dataset, _csv(_name("base-reader"), rows=[*_model("Person"), *_child("Child")]))
    row = _rows(version).get()
    edit_element(version, row.uuid, {"ref": "code"})

    doc = as_lt(render_manifest(version))

    [path] = [key for key in doc["base"] if key.endswith("/Person")]
    assert doc["base"][path]["given"] == {"id": row.uuid, "ref": "code"}
    assert doc["model"][f"{_name('base-reader')}/Child"]["base"] == path
    assert _legacy_base(version).ref == "id"


@pytest.mark.django_db
def test_the_index_of_a_base_is_the_index_the_document_gives_it():
    dataset = _dataset(_name("base-index"))
    version = _import(dataset, _csv(_name("base-index"), prefixes=2, rows=[*_model("Person"), *_child("Child")]))

    doc = as_lt(render_manifest(version))

    [path] = [key for key in doc["base"] if key.endswith("/Person")]
    [row] = _rows(version)
    assert row.index == doc["base"][path]["index"]
    stored = [r.index for r in VersionElement.objects.filter(version=version, current_id__isnull=False)]
    own = [index for index in stored if index is not None]
    assert len(set(own)) == len(own)


@pytest.mark.django_db
def test_backfill_gives_the_base_row_its_content_and_a_unique_index():
    dataset = _dataset(_name("base-backfill"))
    version = _import(
        dataset,
        _csv(_name("base-backfill"), prefixes=2, rows=[*_model("Person"), *_child("First"), *_model("Second")]),
    )

    def content(row: VersionElement) -> tuple:
        element = row.current
        return (
            element.name,
            element.uri,
            element.model_uuid,
            element.ref,
            element.source,
            element.prepare,
            element.level_given,
            element.access,
            _translations(element),
        )

    imported = {row.uuid: content(row) for row in _rows(version)}
    assert len(imported) == 2
    restore_legacy_metadata(version)
    _forget_bases()

    backfill.backfill_bases(django_apps, None)

    rows = list(_rows(version))
    assert {row.uuid: content(row) for row in rows} == imported
    assert all((row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk) for row in rows)
    own = list(VersionElement.objects.filter(version=version, current_id__isnull=False).exclude(index=None))
    assert len({row.index for row in own}) == len(own)


@pytest.mark.django_db
def test_backfill_gives_the_base_of_each_model_sharing_it_its_own_row():
    dataset = _dataset(_name("base-backfill-shared"))
    version = _import(
        dataset, _csv(_name("base-backfill-shared"), rows=[*_model("Person"), *_child("First"), *_model("Second")])
    )
    legacy_uuid = _legacy_base(version).uuid
    restore_legacy_metadata(version)
    _forget_bases()

    backfill.backfill_bases(django_apps, None)

    first = _model_uuid(version, _name("base-backfill-shared"), "First")
    second = _model_uuid(version, _name("base-backfill-shared"), "Second")
    rows = {row.current.model_uuid: row.uuid for row in _rows(version)}
    assert rows == {first: legacy_uuid, second: base_element_uuid(second, legacy_uuid)}


@pytest.mark.django_db
def test_backfill_shares_one_variation_between_versions_with_the_same_content():
    """Two drafts of one file, with the same uuids (the file's `id` cells), have the same base variation."""
    dataset = _dataset(_name("base-shared-version"))
    csv = _csv(
        _name("base-shared-version"),
        rows=[
            *_model("Person", id=PERSON_ID),
            _base("Person", id=BASE_ID, **BASE),
            *_model("Child", id=CHILD_ID),
        ],
    )
    version = _import(dataset, csv)
    _released(version)
    second = create_draft(dataset, version)
    _import(dataset, csv, second)
    restore_legacy_metadata(version)
    restore_legacy_metadata(second)
    _forget_bases()

    backfill.backfill_bases(django_apps, None)

    first_row, second_row = (_rows(v).get() for v in (version, second))
    assert first_row.current_id == second_row.current_id
    assert BaseElement.objects.count() == 1


@pytest.mark.django_db
def test_backfill_gives_no_row_to_a_base_whose_model_has_no_row_in_the_version():
    dataset = _dataset(_name("base-orphan"))
    version = _import(dataset, _csv(_name("base-orphan"), rows=[*_model("Person"), *_child("Child")]))
    VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(ModelElement)
    ).delete()
    restore_legacy_metadata(version)
    _forget_bases()

    backfill.backfill_bases(django_apps, None)

    assert not _rows(version).exists()


@pytest.mark.django_db
def test_a_base_of_a_released_model_resolves_through_the_released_version():
    """`resolve_base_model` finds the model of the released version, so the draft's base row names it (spec 5.8)."""
    released_dataset = _dataset(_name("base-released"))
    released = _import(released_dataset, _csv(_name("base-released"), rows=_model("Person")))
    _released(released)
    dataset = _dataset(_name("base-user"))
    version = _import(
        dataset,
        _csv(_name("base-user"), rows=_child("Child", base=f"/{_name('base-released')}/Person")),
    )

    [row] = _rows(version)
    assert row.current.name == f"{_name('base-released')}/Person"
    child = Model.objects.get(dataset=dataset, metadata_version=version)
    assert child.base.model.metadata_version == released


def test_the_legacy_base_model_link_is_nullable_for_rows_the_new_code_writes():
    assert Base._meta.get_field("model").null
    assert BaseElement._meta.get_field("model_uuid").blank


def _model_and_base_rows(version: Version) -> set[tuple]:
    model_type = ContentType.objects.get_for_model(ModelElement)
    result = set()
    for row in VersionElement.objects.filter(version=version, current_id__isnull=False):
        if row.element_type_id == model_type.pk:
            result.add(("model", row.uuid, row.current.name, row.index))
        elif row.element_type_id == _base_type().pk:
            result.add(("base", row.uuid, row.current.model_uuid, row.current.name, row.index))
    return result


@pytest.mark.django_db
def test_a_re_import_keeps_the_model_and_base_uuids_parents_and_order_when_the_metadata_rows_are_gone():
    # The base uuid is the uuid of its base row in the version, not of a `Metadata` row (spec 5.8, 6.2, 35-1-07).
    dataset = _dataset(_name("base-identity"))
    rows = [*_model("Person"), *_model("Place"), *_child("Child")]
    # The released version keeps `Dataset.name` for the re-import, as in test_services (spec 6.2).
    _released(_import(dataset, _csv(_name("base-identity"), rows=rows)))
    version = _import(dataset, _csv(_name("base-identity"), rows=rows))
    before = _model_and_base_rows(version)
    assert {row[0] for row in before} == {"model", "base"}
    [base] = [row for row in before if row[0] == "base"]
    child_uuid = _model_uuid(version, _name("base-identity"), "Child")
    assert base[2] == child_uuid

    Metadata.objects.filter(metadata_version=version).delete()
    _import(dataset, _csv(_name("base-identity"), rows=rows), version)

    assert _model_and_base_rows(version) == before
    assert Model.objects.filter(dataset=dataset, metadata_version=version, base__isnull=False).exists()


def _ui_model(version: Version, short: str) -> Model:
    """The legacy model of `version` whose name ends with `short`, found by its element key (D-065)."""
    row = next(row for row in _model_rows(version) if row.current.name.endswith(f"/{short}"))
    return Model.objects.get(metadata_version=version, element_uuid=row.uuid)


def _child_uuid(version: Version, short: str) -> str:
    return _ui_model(version, short).element_uuid


def _prop_uuid(version: Version, model_uuid: str, name: str) -> str:
    """The element uuid of the property `name` of the model `model_uuid` in `version`."""
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(PropertyElement), current_id__isnull=False
    )
    return next(row.uuid for row in rows if row.current.model_uuid == model_uuid and row.current.name == name)


@pytest.mark.django_db
def test_model_create_with_a_base_writes_the_base_row_with_the_model_uuid(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-base-create")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=[*_model("Person"), *_model("Place")]))
    person = _ui_model(version, "Person")
    id_prop = Property.objects.get(
        model=person, metadata_version=version, element_uuid=_prop_uuid(version, person.element_uuid, "id")
    )

    form = app.get(reverse("model-create", args=[dataset.pk, version.pk])).forms["model-form"]
    form["name"] = "Child"
    form["base"].force_value([person.pk])
    form["base_level"] = 4
    form["base_ref"].force_value([id_prop.pk])
    form.submit()

    legacy_base = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(Base),
        metadata_version=version,
        object_id=_ui_model(version, "Child").base.pk,
    )
    [row] = [row for row in _rows(version) if row.uuid == legacy_base.uuid]
    assert row.current.model_uuid == _child_uuid(version, "Child")
    assert row.current.name == f"{slug}/Person"
    assert row.current.level_given == 4
    assert row.current.ref == legacy_base.ref == "id"


@pytest.mark.django_db
def test_model_update_that_changes_the_base_moves_the_base_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-base-change")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(slug, rows=[*_model("Person"), *_model("Place"), *_child("Child", base="Person")]),
    )
    place = _ui_model(version, "Place")

    form = app.get(reverse("model-update", args=[dataset.pk, version.pk, "Child"])).forms["model-form"]
    form["base"].force_value([place.pk])
    form.submit()

    [row] = [row for row in _rows(version) if row.current.model_uuid == _child_uuid(version, "Child")]
    assert row.current.name == f"{slug}/Place"
    legacy_base = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(Base),
        metadata_version=version,
        object_id=_ui_model(version, "Child").base.pk,
    )
    assert row.uuid == legacy_base.uuid


@pytest.mark.django_db
def test_model_update_without_a_base_removes_the_base_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-base-remove")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=[*_model("Person"), *_child("Child", base="Person")]))

    form = app.get(reverse("model-update", args=[dataset.pk, version.pk, "Child"])).forms["model-form"]
    form["base"].force_value([])
    form.submit()

    assert _ui_model(version, "Child").base is None
    assert not [row for row in _rows(version) if row.current.model_uuid == _child_uuid(version, "Child")]


@pytest.mark.django_db
def test_model_update_with_the_same_base_edits_the_base_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-base-same")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=[*_model("Person"), *_child("Child", base="Person")]))
    [before] = [row for row in _rows(version) if row.current.model_uuid == _child_uuid(version, "Child")]
    person = _ui_model(version, "Person")

    form = app.get(reverse("model-update", args=[dataset.pk, version.pk, "Child"])).forms["model-form"]
    form["base"].force_value([person.pk])
    form["base_level"] = 3
    form.submit()

    [after] = [row for row in _rows(version) if row.current.model_uuid == _child_uuid(version, "Child")]
    assert after.uuid == before.uuid
    assert after.current.level_given == 3


def _inherit_url(version: Version, dataset_pk: int, model: str, prop: str) -> str:
    return reverse("base-property-create", args=[dataset_pk, version.pk, model, prop])


@pytest.mark.django_db
def test_base_property_create_writes_the_property_row_in_the_draft(app: DjangoTestApp):
    """Guard: the UI inherit writes the property row of the model in the draft at the start (D-008, D-012)."""
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-base-prop")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(slug, rows=[*_model("Person"), {"property": "code", "type": "string"}, *_child("Child", base="Person")]),
    )
    child = _child_uuid(version, "Child")

    app.get(_inherit_url(version, dataset.pk, "Child", "code"))

    uuid_ = _prop_uuid(version, child, "code")
    legacy = Property.objects.get(model=_ui_model(version, "Child"), metadata_version=version, element_uuid=uuid_)
    row = VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(PropertyElement), uuid=uuid_
    )
    assert (row.current.name, row.current.model_uuid) == ("code", child)
    assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)
    assert legacy.element_uuid == row.uuid
    assert row.current.type == ""  # the type is blank: the base gives it (spec 5.8, D-045)


@pytest.mark.django_db
def test_base_property_create_twice_is_refused_and_writes_one_property_row(app: DjangoTestApp):
    """A second inherit of the same property is refused: no second legacy row and no second element row."""
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-base-prop-twice")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(slug, rows=[*_model("Person"), {"property": "code", "type": "string"}, *_child("Child", base="Person")]),
    )
    child = _child_uuid(version, "Child")
    app.get(_inherit_url(version, dataset.pk, "Child", "code"))

    resp = app.get(_inherit_url(version, dataset.pk, "Child", "code"))

    assert resp.status_code == 302
    assert (
        Property.objects.filter(
            model=_ui_model(version, "Child"), element_uuid=_prop_uuid(version, child, "code")
        ).count()
        == 1
    )
    assert PropertyElement.objects.filter(model_uuid=child, name="code").count() == 1


def _base_metadata(version: Version):
    return Metadata.objects.filter(content_type=ContentType.objects.get_for_model(Base), metadata_version=version)


@pytest.mark.django_db
def test_import_writes_no_metadata_row_for_a_base_and_its_element_has_the_values():
    slug = _name("base-no-meta-import")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=[*_model("Person"), *_child("Child")]))

    assert not _base_metadata(version).exists()
    [row] = _rows(version)
    element = row.current
    assert (element.name, element.ref, element.uri) == (f"{slug}/Person", "id", "http://example.com/base")
    assert (element.level_given, element.access, element.source) == (2, "public", "src")
    assert _translations(element) == {"title": {"lt": "Bazė"}, "description": {"lt": "Aprašymas"}}
    assert (row.previous_id, row.origin_id) == (None, version.pk)
    base = _ui_model(version, "Child").base
    assert base.element_uuid == row.uuid
    assert str(base) == f"{slug}/Person"


@pytest.mark.django_db
def test_a_re_import_keeps_the_legacy_base_pk_and_writes_no_metadata_row():
    slug = _name("base-no-meta-reimport")
    dataset = _dataset(slug)
    rows = [*_model("Person"), *_child("Child")]
    version = _import(dataset, _csv(slug, rows=rows))
    pk = _ui_model(version, "Child").base.pk

    _import(dataset, _csv(slug, rows=[*_model("Person"), *_child("Child", level="5")]), version)

    assert _ui_model(version, "Child").base.pk == pk
    assert not _base_metadata(version).exists()
    assert _rows(version).get().current.level_given == 5


@pytest.mark.django_db
def test_model_create_with_a_base_writes_no_base_metadata_row_and_the_element_has_the_values(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-base-no-meta-create")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=[*_model("Person"), *_model("Place")]))
    person = _ui_model(version, "Person")
    id_prop = Property.objects.get(
        model=person, metadata_version=version, element_uuid=_prop_uuid(version, person.element_uuid, "id")
    )

    form = app.get(reverse("model-create", args=[dataset.pk, version.pk])).forms["model-form"]
    form["name"] = "Child"
    form["base"].force_value([person.pk])
    form["base_level"] = 4
    form["base_ref"].force_value([id_prop.pk])
    form.submit()

    assert not _base_metadata(version).exists()
    [row] = [row for row in _rows(version) if row.current.model_uuid == _child_uuid(version, "Child")]
    assert (row.current.name, row.current.level_given, row.current.ref) == (f"{slug}/Person", 4, "id")
    assert _ui_model(version, "Child").base.element_uuid == row.uuid


@pytest.mark.django_db
def test_model_update_that_changes_the_base_writes_no_base_metadata_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-base-no-meta-change")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(slug, rows=[*_model("Person"), *_model("Place"), *_child("Child", base="Person")]),
    )
    before = list(_base_metadata(version).order_by("pk").values())
    place = _ui_model(version, "Place")

    form = app.get(reverse("model-update", args=[dataset.pk, version.pk, "Child"])).forms["model-form"]
    form["base"].force_value([place.pk])
    form.submit()

    assert list(_base_metadata(version).order_by("pk").values()) == before
    [row] = [row for row in _rows(version) if row.current.model_uuid == _child_uuid(version, "Child")]
    assert row.current.name == f"{slug}/Place"
    assert _ui_model(version, "Child").base.element_uuid == row.uuid


@pytest.mark.django_db
def test_model_update_with_the_same_base_writes_no_base_metadata_row_and_edits_the_element(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-base-no-meta-same")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=[*_model("Person"), *_child("Child", base="Person")]))
    before = list(_base_metadata(version).order_by("pk").values())
    person = _ui_model(version, "Person")

    form = app.get(reverse("model-update", args=[dataset.pk, version.pk, "Child"])).forms["model-form"]
    form["base"].force_value([person.pk])
    form["base_level"] = 3
    form.submit()

    assert list(_base_metadata(version).order_by("pk").values()) == before
    [row] = [row for row in _rows(version) if row.current.model_uuid == _child_uuid(version, "Child")]
    assert row.current.level_given == 3


@pytest.mark.django_db
def test_a_base_shared_by_two_models_is_still_exported_for_the_second_when_the_first_drops_it():
    dataset = _dataset(_name("base-shared-drop"))
    version = _import(
        dataset,
        _csv(_name("base-shared-drop"), rows=[*_model("Person"), *_child("First"), *_model("Second")]),
    )
    second = _model_uuid(version, _name("base-shared-drop"), "Second")

    _import(
        dataset,
        _csv(
            _name("base-shared-drop"),
            rows=[*_model("Person"), *_model("First"), _base("Person", **BASE), *_model("Second")],
        ),
        version,
    )

    [row] = [row for row in _rows(version) if row.current.model_uuid == second]
    rows = list(datasets_to_tabular(dataset, version=version))
    [base_row] = [r for r in rows if (r["base"] or "") == "Person"]
    assert [r["model"] for r in rows if r["model"]][-1] == "Second"
    assert base_row["id"] == row.uuid


@pytest.mark.django_db
def test_backfill_gives_a_legacy_base_the_uuid_of_its_metadata_row_in_its_version():
    backfill = importlib.import_module("vitrina.structure.migrations.0063_base_element_uuid_backfill")
    slug = _name("base-key-backfill")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Person")))
    other = create_draft(dataset, _released(version))
    base_type = ContentType.objects.get_for_model(Base)

    def legacy(*rows: tuple[str, Version]) -> Base:
        base = Base.objects.create(metadata_version=version)
        for uuid_, meta_version in rows:
            Metadata.objects.create(
                dataset=dataset,
                uuid=uuid_,
                content_type=base_type,
                object_id=base.pk,
                metadata_version=meta_version,
                version=1,
            )
        return base

    with_row = legacy(("uuid-a", version))
    other_version_only = legacy(("uuid-b", other))
    first_of_two = legacy(("uuid-c1", version), ("uuid-c2", version))
    none = Base.objects.create(metadata_version=version)

    backfill.backfill_element_uuid(django_apps, None)

    assert Base.objects.get(pk=with_row.pk).element_uuid == "uuid-a"
    assert Base.objects.get(pk=other_version_only.pk).element_uuid == ""
    assert Base.objects.get(pk=first_of_two.pk).element_uuid == "uuid-c1"
    assert Base.objects.get(pk=none.pk).element_uuid == ""
    assert Metadata.objects.filter(content_type=base_type).count() == 4
