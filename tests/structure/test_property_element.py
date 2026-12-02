"""The property row of a version: dual write, parent link, backfill, the reader, the index and the fork (spec 6.2, 6.3, 6.5,
6.8 Phase 3, 6.9; task 28)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import translation
from django_webtest import DjangoTestApp

from tests.structure.test_dataset_header import _csv, _header, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.helpers import as_lt, restore_legacy_metadata
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.helpers import get_type_repr
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import (
    DatasetHeader,
    Metadata,
    Model,
    ModelElement,
    Property,
    PropertyElement,
    PropertyList,
    Version,
    VersionElement,
)
from vitrina.structure.services import create_draft, edit_element
from vitrina.users.factories import UserFactory

backfill = importlib.import_module("vitrina.structure.migrations.0037_property_element_backfill")
flags = importlib.import_module("vitrina.structure.migrations.0054_element_flags")


def _property_type() -> ContentType:
    return ContentType.objects.get_for_model(PropertyElement)


def _model_type() -> ContentType:
    return ContentType.objects.get_for_model(ModelElement)


def _legacy_type() -> ContentType:
    return ContentType.objects.get_for_model(Property)


def _rows(version: Version):
    return VersionElement.objects.filter(version=version, element_type=_property_type(), current_id__isnull=False)


def _uuid(version: Version, name: str) -> str:
    """The element uuid of the property `name` in `version`."""
    return next(row.uuid for row in _rows(version) if row.current.name == name)


def _legacy(version: Version, name: str) -> Property:
    """The legacy `Property` row of the property `name` in `version`, found by its element key (D-065)."""
    return Property.objects.get(metadata_version=version, element_uuid=_uuid(version, name))


def _model_uuid(version: Version, name: str) -> str:
    """The uuid of the model whose name ends with `name`, from its model row in `version`."""
    for row in VersionElement.objects.filter(version=version, element_type=_model_type(), current_id__isnull=False):
        if row.current.name.endswith(f"/{name}"):
            return row.uuid
    raise AssertionError(f"No model {name} in version {version.pk}.")


def _translations(element: PropertyElement) -> dict[str, dict[str, str]]:
    rows = element.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


def _forget_properties() -> None:
    """Makes the property rows look like old ones: none, as before the import wrote them."""
    VersionElement.objects.filter(element_type=_property_type()).delete()
    PropertyElement.objects.all().delete()


def _current_id(version: Version, element_type: ContentType, uuid: str) -> int:
    return VersionElement.objects.get(version=version, element_type=element_type, uuid=uuid).current_id


def _model_with_properties(*properties: dict) -> list[dict]:
    """A model `Person` with its key property `id` and the given property rows."""
    return [*_model("Person", title="Asmuo"), *properties]


def _name_property(**cells) -> dict:
    return {
        "property": "name",
        "type": "string required unique",
        "level": "4",
        "status": "completed",
        "access": "public",
        "visibility": "public",
        "uri": "dct:x",
        "eli": "https://a.example/law",
        "source": "src",
        "title": "Vardas",
        "description": "Aprašymas",
        **cells,
    }


@pytest.mark.django_db
def test_import_writes_one_property_row_with_the_same_content_and_no_metadata_row():
    dataset = _dataset(_name("props"))
    version = _import(dataset, _csv(_name("props"), rows=_model_with_properties(_name_property())))

    row = _rows(version).get(uuid=_uuid(version, "name"))
    element = row.current
    assert not Metadata.objects.filter(content_type=_legacy_type(), metadata_version=version).exists()
    assert _legacy(version, "name").element_uuid == row.uuid == element.uuid
    assert element.name == "name"
    assert (element.uri, element.source, element.level_given) == ("dct:x", "src", 4)
    assert (element.type, element.type_args) == ("string", "")
    assert (element.required, element.unique) == (True, True)
    assert (element.access, element.visibility, element.status) == ("public", "public", "completed")
    assert (element.eli, element.model_uuid) == ("https://a.example/law", _model_uuid(version, "Person"))
    assert _translations(element) == {"title": {"lt": "Vardas"}, "description": {"lt": "Aprašymas"}}
    assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)


@pytest.mark.django_db
def test_type_args_and_flags_are_stored_as_the_metadata_has_them_and_the_cell_is_rendered_from_them():
    dataset = _dataset(_name("type-cell"))
    version = _import(
        dataset,
        _csv(
            _name("type-cell"),
            rows=_model_with_properties(
                {"property": "amount", "type": "decimal(10,2) unique"},
                {"property": "plain", "type": "string"},
            ),
        ),
    )

    amount = _rows(version).get(uuid=_uuid(version, "amount")).current
    plain = _rows(version).get(uuid=_uuid(version, "plain")).current
    assert (amount.type, amount.type_args, amount.required, amount.unique) == ("decimal", "10, 2", False, True)
    assert (plain.type, plain.type_args, plain.required, plain.unique) == ("string", "", False, False)
    doc = as_lt(render_manifest(version))
    path = f"{_header(version).name}/Person/amount"
    assert doc["property"][path]["given"]["type"] == get_type_repr(
        _rows(version).get(uuid=_uuid(version, "amount")).current
    )


@pytest.mark.django_db
def test_a_property_that_is_no_longer_in_the_import_is_removed_from_the_draft():
    dataset = _dataset(_name("removed-prop"))
    version = _import(
        dataset,
        _csv(
            _name("removed-prop"),
            rows=_model_with_properties({"property": "a", "type": "string"}, {"property": "b", "type": "string"}),
        ),
    )
    assert {row.current.name for row in _rows(version)} == {"id", "a", "b"}

    _import(
        dataset, _csv(_name("removed-prop"), rows=_model_with_properties({"property": "a", "type": "string"})), version
    )

    assert {row.current.name for row in _rows(version)} == {"id", "a"}


@pytest.mark.django_db
def test_properties_of_a_model_that_is_no_longer_in_the_import_are_removed_with_it():
    dataset = _dataset(_name("removed-model"))
    version = _import(
        dataset,
        _csv(_name("removed-model"), rows=[*_model("Person", title="Asmuo"), *_model("Place", title="Vieta")]),
    )
    place = _model_uuid(version, "Place")
    assert {row.current.model_uuid for row in _rows(version)} == {place, _model_uuid(version, "Person")}

    _import(dataset, _csv(_name("removed-model"), rows=_model("Person", title="Asmuo")), version)

    assert {row.current.model_uuid for row in _rows(version)} == {_model_uuid(version, "Person")}


@pytest.mark.django_db
def test_render_reads_the_property_content_from_the_property_row():
    """The content comes from `PropertyElement`: a change there shows, and the Metadata row is not read for it."""
    dataset = _dataset(_name("reader"))
    version = _import(dataset, _csv(_name("reader"), rows=_model_with_properties(_name_property())))
    edit_element(version, _uuid(version, "name"), {"title": {"lt": "Pakeistas"}})

    doc = as_lt(render_manifest(version))

    path = f"{_header(version).name}/Person/name"
    assert doc["property"][path]["given"]["title"] == "Pakeistas"
    assert _legacy(version, "name").title == "Pakeistas"


@pytest.mark.django_db
def test_a_nested_property_is_under_its_parent_and_a_parent_that_is_not_given_gets_no_row():
    dataset = _dataset(_name("nested"))
    version = _import(
        dataset,
        _csv(_name("nested"), rows=_model_with_properties({"property": "contact.name", "type": "string"})),
    )

    assert {row.current.name for row in _rows(version)} == {"id", "contact.name"}
    assert Property.objects.filter(metadata_version=version, given=False).exists()
    doc = as_lt(render_manifest(version))
    model_path = f"{_header(version).name}/Person"
    assert doc["property"][f"{model_path}/contact.name"]["parent"]["path"] == model_path


@pytest.mark.django_db
def test_the_index_of_a_property_follows_the_models_and_is_the_document_index():
    dataset = _dataset(_name("index"))
    version = _import(
        dataset,
        _csv(
            _name("index"),
            prefixes=2,
            rows=[
                *_model("Person", title="Asmuo"),
                {"property": "a", "type": "string"},
                {"property": "b", "type": "string"},
                *_model("Place", title="Vieta"),
                {"property": "c", "type": "string"},
            ],
        ),
    )
    stored = [row.index for row in VersionElement.objects.filter(version=version, current_id__isnull=False)]
    assert len(set(stored)) == len(stored)

    doc = as_lt(render_manifest(version))

    indexes = {row.current.name: row.index for row in _rows(version)}
    prefix = _header(version).name
    assert indexes["a"] == doc["property"][f"{prefix}/Person/a"]["index"]
    assert indexes["c"] == doc["property"][f"{prefix}/Place/c"]["index"]


@pytest.mark.django_db
def test_backfill_gives_a_root_property_row_with_its_content_and_a_unique_index():
    dataset = _dataset(_name("backfill"))
    version = _import(
        dataset,
        _csv(
            _name("backfill"),
            prefixes=2,
            rows=_model_with_properties(_name_property(), {"property": "plain", "type": "string"}),
        ),
    )

    def content(row: VersionElement) -> tuple:
        element = row.current
        return (
            element.name,
            element.model_uuid,
            element.type,
            element.type_args,
            element.required,
            element.unique,
            element.level_given,
            element.access,
            element.visibility,
            element.uri,
            element.eli,
            _translations(element),
        )

    imported = {row.uuid: content(row) for row in _rows(version)}
    restore_legacy_metadata(version)
    _forget_properties()

    backfill.backfill_properties(django_apps, None)

    rows = list(_rows(version))
    assert {row.uuid for row in rows} == set(imported)
    assert all((row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk) for row in rows)
    for row in rows:
        assert content(row) == imported[row.uuid]
    own = list(VersionElement.objects.filter(version=version, current_id__isnull=False))
    assert len({row.index for row in own}) == len(own)
    model_top = max(row.index for row in own if row.element_type_id == _model_type().pk)
    assert min(row.index for row in rows) > model_top
    header = next(row for row in own if row.element_type_id == ContentType.objects.get_for_model(DatasetHeader).pk)
    assert header.index < model_top


@pytest.mark.django_db
def test_backfill_shares_one_variation_between_versions_with_the_same_content():
    dataset = _dataset(_name("shared"))
    version = _import(dataset, _csv(_name("shared"), rows=_model_with_properties(_name_property())))
    second = VersionFactory(
        dataset=dataset,
        parent=version,
        draft=True,
        status=VersionStatus.DRAFT,
        major=version.major,
        minor=version.minor,
        patch=version.patch,
    )
    # The second version holds the same legacy rows, so the backfill reads the same content for it.
    restore_legacy_metadata(version)
    for meta in Metadata.objects.filter(metadata_version=version):
        meta.pk = None
        meta.metadata_version = second
        meta.save()
    _forget_properties()

    backfill.backfill_properties(django_apps, None)

    first_row = _rows(version).get(uuid=_uuid(version, "name"))
    second_row = _rows(second).get(uuid=_uuid(version, "name"))
    assert first_row.current_id == second_row.current_id
    assert PropertyElement.objects.filter(uuid=first_row.uuid).count() == 1


@pytest.mark.django_db
def test_backfill_gives_no_row_to_a_property_that_is_not_given():
    dataset = _dataset(_name("not-given"))
    version = _import(
        dataset,
        _csv(_name("not-given"), rows=_model_with_properties({"property": "contact.name", "type": "string"})),
    )
    restore_legacy_metadata(version)
    _forget_properties()

    backfill.backfill_properties(django_apps, None)

    assert {row.current.name for row in _rows(version)} == {"id", "contact.name"}


@pytest.mark.django_db
def test_backfill_reads_a_null_flag_as_false_and_a_null_text_as_no_translation():
    dataset = _dataset(_name("nulls"))
    version = _import(dataset, _csv(_name("nulls"), rows=_model_with_properties(_name_property())))
    restore_legacy_metadata(version)
    Metadata.objects.filter(metadata_version=version, content_type=_legacy_type(), name="name").update(
        required=None, unique=None, title=None
    )
    _forget_properties()

    backfill.backfill_properties(django_apps, None)

    element = _rows(version).get(uuid=_uuid(version, "name")).current
    assert (element.required, element.unique) == (False, False)
    assert _translations(element)["title"] == {}


@pytest.mark.django_db
def test_editing_one_property_forks_only_that_property_not_its_model():
    dataset = _dataset(_name("fork"))
    version = _import(
        dataset,
        _csv(_name("fork"), rows=_model_with_properties(_name_property(), {"property": "other", "type": "string"})),
    )
    Version.objects.filter(pk=version.pk).update(
        draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0
    )
    version.refresh_from_db()
    draft = create_draft(dataset, version)
    name, other = _uuid(version, "name"), _uuid(version, "other")
    model = _model_uuid(version, "Person")
    model_type, property_type = _model_type(), _property_type()
    before = {
        "model": _current_id(version, model_type, model),
        "name": _current_id(version, property_type, name),
        "other": _current_id(version, property_type, other),
    }
    assert _current_id(draft, property_type, name) == before["name"]

    edit_element(draft, name, {"title": {"lt": "Naujas"}})

    assert _current_id(draft, property_type, name) != before["name"]
    assert _current_id(version, property_type, name) == before["name"]
    assert _current_id(draft, model_type, model) == before["model"]
    assert _current_id(draft, property_type, other) == before["other"]


@pytest.mark.django_db
def test_a_second_import_in_another_language_adds_that_language_and_keeps_the_other():
    dataset = _dataset(_name("languages"))
    version = _import(dataset, _csv(_name("languages"), rows=_model_with_properties(_name_property())))
    with translation.override("en"):
        _import(dataset, _csv(_name("languages"), rows=_model_with_properties(_name_property(title="Name"))), version)

    element = _rows(version).get(uuid=_uuid(version, "name")).current
    assert _translations(element)["title"] == {"lt": "Vardas", "en": "Name"}


@pytest.mark.django_db
def test_backfill_gives_no_row_to_a_property_whose_model_is_not_in_the_version():
    dataset = _dataset(_name("orphan"))
    version = _import(dataset, _csv(_name("orphan"), rows=_model_with_properties(_name_property())))
    restore_legacy_metadata(version)
    Metadata.objects.filter(metadata_version=version, content_type=ContentType.objects.get_for_model(Model)).delete()
    _forget_properties()

    backfill.backfill_properties(django_apps, None)

    assert not _rows(version).exists()


def _reference_rows(ref: str) -> list[dict]:
    """A `Continent` with the keys `id` and `code`, and a `Country` whose `continent` refers to it by `ref`."""
    return [
        *_model("Continent", title="Žemynas"),
        {"property": "code", "type": "string"},
        *_model("Country"),
        {"property": "continent", "type": "ref", "ref": ref},
    ]


@pytest.mark.django_db
def test_import_stores_the_keys_of_a_reference_that_the_property_list_has():
    dataset = _dataset(_name("ref-keys"))
    version = _import(dataset, _csv(_name("ref-keys"), rows=_reference_rows("Continent[id, code, missing]")))

    assert _rows(version).get(uuid=_uuid(version, "continent")).current.ref_props == "id, code"
    assert _rows(version).get(uuid=_uuid(version, "code")).current.ref_props == ""


@pytest.mark.django_db
def test_a_changed_reference_changes_the_keys_of_the_property_row():
    dataset = _dataset(_name("ref-change"))
    version = _import(dataset, _csv(_name("ref-change"), rows=_reference_rows("Continent[id]")))
    _import(dataset, _csv(_name("ref-change"), rows=_reference_rows("Continent[id, code]")), version)

    assert _rows(version).get(uuid=_uuid(version, "continent")).current.ref_props == "id, code"


@pytest.mark.django_db
def test_backfill_gives_a_reference_row_the_keys_of_its_property_list():
    dataset = _dataset(_name("ref-backfill"))
    version = _import(dataset, _csv(_name("ref-backfill"), rows=_reference_rows("Continent[id, code]")))
    restore_legacy_metadata(version)
    PropertyElement.objects.update(ref_props="")

    flags.backfill_element_flags(django_apps, None)

    assert _rows(version).get(uuid=_uuid(version, "continent")).current.ref_props == "id, code"


def _property_rows(version: Version) -> set[tuple]:
    """Each property row of `version`: uuid, model link, index, name, reference and derived names."""
    return {
        (row.uuid, row.current.model_uuid, row.index, row.current.name, row.current.ref, row.current.ref_props)
        for row in _rows(version)
    }


@pytest.mark.django_db
def test_a_re_import_keeps_the_property_uuids_links_order_and_references_when_the_metadata_rows_are_gone():
    # The links of a property are read from its element rows, not from `Metadata` (spec 6.2, 6.4, 35-1-07).
    dataset = _dataset(_name("prop-identity"))
    rows = [
        *_model("Place", title="Vieta"),
        *_model("Person", title="Asmuo"),
        {"property": "place", "type": "ref", "ref": "Place[id]"},
        {"property": "place.id", "count": "5"},
        {"property": "contact.name", "type": "string"},
        {"property": "title", "type": "string", "title": "Pavadinimas"},
    ]
    text = _csv(_name("prop-identity"), rows=rows)
    # The released version keeps `Dataset.name` for the re-import, as in test_services (spec 6.2).
    released = _import(dataset, text)
    Version.objects.filter(pk=released.pk).update(draft=False, major=1, minor=0, patch=0)
    version = _import(dataset, text)
    before = _property_rows(version)
    assert {row[3] for row in before} == {"id", "place", "place.id", "contact.name", "title"}
    [place] = [row for row in before if row[3] == "place"]
    assert place[4].endswith("/Place") and place[5] == "id"
    assert place[1] == _model_uuid(version, "Person")
    derived = _legacy(version, "place.id")
    assert derived.property is not None

    Metadata.objects.filter(metadata_version=version).delete()
    _import(dataset, text, version)

    assert _property_rows(version) == before
    assert _legacy(version, "place").ref_model is not None
    assert _legacy(version, "place.id").property.name == "place"
    implicit = Property.objects.filter(metadata_version=version, given=False)
    assert implicit.count() == 1
    assert _legacy(version, "contact.name").property_id == implicit.get().pk


@pytest.mark.django_db
def test_a_re_import_keeps_one_implicit_parent_of_a_derived_property():
    # The implicit parent has no element row, so it is found by the run, not by `Metadata` (spec 6.9, D-024).
    dataset = _dataset(_name("implicit-parent"))
    text = _csv(
        _name("implicit-parent"),
        rows=[
            *_model("Person"),
            {"property": "contact.name", "type": "string"},
            {"property": "contact.id", "count": "5"},
        ],
    )
    version = _import(dataset, text)
    _import(dataset, text, version)
    _import(dataset, text, version)

    implicit = Property.objects.filter(metadata_version=version, given=False)
    assert implicit.count() == 1
    children = Property.objects.filter(metadata_version=version, given=True, property__isnull=False)
    assert set(children.values_list("property_id", flat=True)) == {implicit.get().pk}
    assert children.count() == 2


def _legacy_model(version: Version, short: str) -> Model:
    """The legacy model whose element row name ends with `short`, found by its element key (D-065)."""
    row = next(row for row in _model_rows(version) if row.current.name.endswith(f"/{short}"))
    return Model.objects.get(metadata_version=version, element_uuid=row.uuid)


def _model_rows(version: Version) -> list[VersionElement]:
    return list(VersionElement.objects.filter(version=version, element_type=_model_type(), current_id__isnull=False))


def _release(version: Version) -> Version:
    Version.objects.filter(pk=version.pk).update(draft=False, major=1, minor=0, patch=0)
    version.refresh_from_db()
    return version


def _legacy_prop_of(version: Version, model: Model, name: str) -> Property:
    """The legacy property `name` of the legacy `model`, found by its element key (D-065)."""
    row = next(
        row for row in _rows(version) if row.current.name == name and row.current.model_uuid == model.element_uuid
    )
    return Property.objects.get(model=model, metadata_version=version, element_uuid=row.uuid)


def _element_of(version: Version, uuid: str) -> VersionElement:
    return VersionElement.objects.get(
        version=version, element_type=_property_type(), uuid=uuid, current_id__isnull=False
    )


@pytest.mark.django_db
def test_property_create_writes_the_property_row_and_no_metadata_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-prop-create")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Person", title="Asmuo")))

    form = app.get(reverse("property-create", args=[dataset.pk, version.pk, "Person"])).forms["property-form"]
    form["name"] = "code"
    form["type"] = "string"
    form["title"] = "Kodas"
    form["description"] = "Aprašymas"
    form["source"] = "CODE"
    form["level"] = 3
    form["access"] = Metadata.OPEN
    form["visibility"] = Metadata.VISIBILITY_PUBLIC
    form.submit()

    legacy = _legacy(version, "code")
    row = _element_of(version, _uuid(version, "code"))
    element = row.current
    assert row.kind == ChangeKind.MINOR
    assert legacy.element_uuid == row.uuid
    assert not Metadata.objects.filter(content_type=_legacy_type(), metadata_version=version, name="code").exists()
    assert element.name == "code"
    assert element.model_uuid == _model_uuid(version, "Person")
    assert element.type == "string"
    assert element.required is False and element.unique is False
    assert element.source == "CODE"
    assert element.level_given == 3
    assert element.status == "develop"
    assert element.access == "open"
    assert element.visibility == "public"
    assert element.ref == ""
    assert element.ref_props == ""
    assert _translations(element) == {"title": {"lt": "Kodas"}, "description": {"lt": "Aprašymas"}}


@pytest.mark.django_db
def test_property_create_with_a_reference_writes_the_ref_and_its_keys(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-prop-ref-create")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(
            slug,
            rows=[
                *_model("Continent", title="Žemynas"),
                {"property": "code", "type": "string"},
                *_model("Country"),
            ],
        ),
    )
    continent = _legacy_model(version, "Continent")
    id_prop = _legacy_prop_of(version, continent, "id")
    code_prop = _legacy_prop_of(version, continent, "code")

    form = app.get(reverse("property-create", args=[dataset.pk, version.pk, "Country"])).forms["property-form"]
    form["name"] = "continent"
    form["type"] = "ref"
    form["ref"].force_value(continent.element_uuid)
    form["ref_props"].force_value([id_prop.element_uuid, code_prop.element_uuid])
    form.submit()

    legacy = _legacy(version, "continent")
    element = _element_of(version, _uuid(version, "continent")).current
    legacy_keys = [row.property.name for row in PropertyList.objects.filter(object_id=legacy.pk).order_by("order")]
    assert legacy_keys == ["id", "code"]
    assert element.ref != ""
    assert element.ref_props == ", ".join(legacy_keys) == "id, code"


@pytest.mark.django_db
def test_property_update_writes_the_values_and_the_flags_to_the_property_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-prop-update")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model_with_properties(_name_property(uri=""))))
    uuid = _uuid(version, "name")

    form = app.get(reverse("property-update", args=[dataset.pk, version.pk, "Person", "name"])).forms["property-form"]
    form["title"] = "Vardas keičiamas"
    form["source"] = "NEW"
    form["level"] = 2
    form.submit()

    element = _element_of(version, uuid).current
    assert element.name == "name"
    assert element.type == "string"
    assert element.required is True and element.unique is True
    assert element.source == "NEW"
    assert element.level_given == 2
    assert _translations(element)["title"] == {"lt": "Vardas keičiamas"}


@pytest.mark.django_db
def test_property_update_writes_the_reference_and_its_keys_to_the_property_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-prop-ref-update")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_reference_rows("Continent[id]")))
    continent = _legacy_model(version, "Continent")
    id_prop = _legacy_prop_of(version, continent, "id")
    code_prop = _legacy_prop_of(version, continent, "code")

    form = app.get(reverse("property-update", args=[dataset.pk, version.pk, "Country", "continent"])).forms[
        "property-form"
    ]
    form["ref"].force_value(continent.element_uuid)
    form["ref_props"].force_value([code_prop.element_uuid, id_prop.element_uuid])
    form.submit()

    element = _element_of(version, _uuid(version, "continent")).current
    assert element.ref != ""
    assert element.ref_props == "code, id"


@pytest.mark.django_db
def test_property_update_forks_only_the_edited_property(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-prop-fork")
    dataset = _dataset(slug)
    rows = _csv(slug, rows=_model_with_properties(_name_property(uri=""), {"property": "code", "type": "string"}))
    released = _release(_import(dataset, rows))
    draft = create_draft(dataset)
    _import(dataset, rows, draft)  # the draft's legacy rows: the update view reads them
    name_uuid = _uuid(draft, "name")
    code_uuid = _uuid(draft, "code")
    model_uuid = _model_uuid(draft, "Person")
    name_before = _current_id(released, _property_type(), name_uuid)
    code_before = _current_id(released, _property_type(), code_uuid)
    model_before = _current_id(released, _model_type(), model_uuid)

    form = app.get(reverse("property-update", args=[dataset.pk, draft.pk, "Person", "name"])).forms["property-form"]
    form["title"] = "Vardas keičiamas"
    form.submit()

    edited = _element_of(draft, name_uuid)
    assert edited.current_id != name_before
    assert edited.current.safe_translation_getter("title", any_language=True) == "Vardas keičiamas"
    assert edited.kind == ChangeKind.PATCH
    assert "title" in edited.change
    assert _current_id(draft, _property_type(), code_uuid) == code_before
    assert _current_id(draft, _model_type(), model_uuid) == model_before
    assert _current_id(released, _property_type(), name_uuid) == name_before
