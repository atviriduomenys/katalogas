"""The model row of a version: dual write, backfill, the reader and the index (spec 6.2, 6.5, 6.8 Phase 3, 6.9; task 27)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import translation
from django_webtest import DjangoTestApp

from tests.structure.test_dataset_header import _csv, _header, _model, _name
from tests.structure.test_distribution_element import _resource
from tests.structure.test_implied import _replace
from tests.structure.test_manifest_dependencies import (
    A_CSV,
    CHILD_CSV,
    GROUP,
    IS_CSV,
    _dataset,
    _import,
    _pin,
)
from tests.structure.helpers import as_lt, lt_arguments, restore_legacy_metadata
from vitrina.datasets.models import DCATResourceSubclass
from vitrina.resources.models import DatasetDistribution
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure import spinta as adapter
from vitrina.structure.factories import VersionFactory
from vitrina.structure.manifest import render_manifest
from vitrina.structure.manifest_build import _implied_by_index
from vitrina.structure.models import (
    Base,
    BaseElement,
    DatasetHeader,
    DistributionElement,
    Metadata,
    Model,
    ModelElement,
    Property,
    PropertyElement,
    Version,
    VersionElement,
)
from vitrina.structure.services import create_draft, edit_element, pin_base, record_implied
from vitrina.users.factories import UserFactory

backfill = importlib.import_module("vitrina.structure.migrations.0035_model_element_backfill")
flags = importlib.import_module("vitrina.structure.migrations.0054_element_flags")


def _model_type() -> ContentType:
    return ContentType.objects.get_for_model(ModelElement)


def _rows(version: Version):
    return VersionElement.objects.filter(version=version, element_type=_model_type(), current_id__isnull=False)


def _legacy(version: Version, uuid: str) -> Metadata:
    """The `Metadata` row of the model `uuid` of `version`, as the backfills read it (restored by the test)."""
    return Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(Model), metadata_version=version, uuid=uuid
    )


def _legacy_row(version: Version, uuid: str) -> Model:
    """The legacy `Model` row of the element `uuid` of `version`, found by its element key (D-065)."""
    return Model.objects.get(metadata_version=version, element_uuid=uuid)


def _translations(element: ModelElement) -> dict[str, dict[str, str]]:
    rows = element.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


def _forget_models(version: Version | None = None) -> None:
    """Makes the model rows look like old ones: none, as before the import wrote them."""
    rows = VersionElement.objects.filter(element_type=_model_type())
    if version is not None:
        rows = rows.filter(version=version)
    rows.delete()
    if version is None:
        ModelElement.objects.all().delete()


def _two_models() -> list[dict]:
    return [
        *_model("Person", title="Asmuo", description="Aprašymas", level="3", access="public"),
        *_model("Place", title="Vieta", visibility="package", eli="https://a.example/law"),
    ]


@pytest.mark.django_db
def test_import_writes_one_model_row_with_the_same_content_and_no_metadata_row():
    dataset = _dataset(_name("dual"))
    version = _import(
        dataset,
        _csv(
            _name("dual"),
            rows=_model(
                "Person",
                title="Asmuo",
                description="Aprašymas",
                level="3",
                access="public",
                visibility="public",
                uri="dct:x",
                eli="https://a.example/law",
                source="src",
                ref="id",
                status="completed",
                prepare="a",
            ),
        ),
    )

    row = _rows(version).get()
    element = row.current
    legacy = _legacy_row(version, row.uuid)
    assert not Metadata.objects.filter(content_type=ContentType.objects.get_for_model(Model), metadata_version=version)
    assert legacy.element_uuid == row.uuid
    assert element.name == f"{_name('dual')}/Person"
    assert element.uri == "dct:x"
    assert element.level_given == 3
    assert (element.access, element.visibility, element.status) == ("public", "public", "completed")
    assert (element.eli, element.source, element.ref, element.prepare) == (
        "https://a.example/law",
        "src",
        "id",
        "a",
    )
    assert _translations(element) == {"title": {"lt": "Asmuo"}, "description": {"lt": "Aprašymas"}}
    assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)


@pytest.mark.django_db
def test_import_writes_the_status_the_export_writes_when_none_is_given():
    """A model with no status cell has the default status in its element row, and the export writes it (6.9)."""
    dataset = _dataset(_name("default-status"))
    version = _import(dataset, _csv(_name("default-status"), rows=_model("Person")))
    row = _rows(version).get()

    assert row.current.status == "develop"


@pytest.mark.django_db
def test_a_second_import_in_another_language_adds_that_language_and_keeps_the_other():
    dataset = _dataset(_name("languages"))
    version = _import(dataset, _csv(_name("languages"), rows=_model("Person", title="Asmuo")))
    with translation.override("en"):
        _import(dataset, _csv(_name("languages"), rows=_model("Person", title="Person")), version)

    element = _rows(version).get().current
    assert _translations(element)["title"] == {"lt": "Asmuo", "en": "Person"}


@pytest.mark.django_db
def test_a_model_that_is_no_longer_in_the_import_is_removed_from_the_draft():
    dataset = _dataset(_name("removed"))
    version = _import(dataset, _csv(_name("removed"), rows=_two_models()))
    assert _rows(version).count() == 2

    _import(dataset, _csv(_name("removed"), rows=_model("Person", title="Asmuo")), version)

    assert [row.current.name for row in _rows(version)] == [f"{_name('removed')}/Person"]


@pytest.mark.django_db
def test_render_reads_the_model_content_from_the_model_row():
    """The content comes from `ModelElement`: a change there shows, and the Metadata row is not read for it."""
    dataset = _dataset(_name("reader"))
    version = _import(dataset, _csv(_name("reader"), rows=_model("Person", title="Asmuo")))
    row = _rows(version).get()
    edit_element(version, row.uuid, {"title": {"lt": "Pakeistas"}})

    doc = as_lt(render_manifest(version))

    path = f"{_header(version).name}/Person"
    assert doc["model"][path]["given"]["title"] == "Pakeistas"
    assert _legacy_row(version, row.uuid).title == "Pakeistas"


@pytest.mark.django_db
def test_the_index_of_a_model_is_the_index_the_document_gives_it():
    dataset = _dataset(_name("index"))
    version = _import(dataset, _csv(_name("index"), prefixes=2, rows=_two_models()))
    header_index = VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader)
    ).index

    doc = as_lt(render_manifest(version))

    indexes = {row.current.name: row.index for row in _rows(version)}
    assert indexes[f"{_name('index')}/Person"] == doc["model"][f"{_header(version).name}/Person"]["index"]
    assert indexes[f"{_name('index')}/Place"] == doc["model"][f"{_header(version).name}/Place"]["index"]
    model_indexes = list(indexes.values())
    assert len(set(model_indexes + [header_index])) == 3


@pytest.mark.django_db
def test_backfill_gives_a_root_model_row_with_its_content_and_a_unique_index():
    dataset = _dataset(_name("backfill"))
    version = _import(dataset, _csv(_name("backfill"), prefixes=2, rows=_two_models()))
    imported = {row.uuid: row.current for row in _rows(version)}
    imported_values = {
        uuid: (
            element.name,
            element.level_given,
            element.access,
            element.visibility,
            element.eli,
            _translations(element),
        )
        for uuid, element in imported.items()
    }
    restore_legacy_metadata(version)
    _forget_models(version)

    backfill.backfill_models(django_apps, None)

    rows = list(_rows(version))
    assert {row.uuid for row in rows} == set(imported)
    assert all((row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk) for row in rows)
    header = VersionElement.objects.get(version=version, element_type=ContentType.objects.get_for_model(DatasetHeader))
    assert len({row.index for row in rows} | {header.index}) == len(rows) + 1
    for row in rows:
        element = row.current
        assert (
            element.name,
            element.level_given,
            element.access,
            element.visibility,
            element.eli,
            _translations(element),
        ) == (imported_values[row.uuid])
        assert element.uri == ""


@pytest.mark.django_db
def test_backfill_shares_one_variation_between_versions_with_the_same_content():
    dataset = _dataset(_name("shared"))
    version = _import(dataset, _csv(_name("shared"), rows=_model("Person", access="protected")))
    second = VersionFactory(
        dataset=dataset,
        parent=version,
        draft=True,
        status=VersionStatus.DRAFT,
        major=version.major,
        minor=version.minor,
        patch=version.patch,
    )
    restore_legacy_metadata(version)
    meta = _legacy(version, _rows(version).get().uuid)
    meta.pk = None
    meta.metadata_version = second
    meta.save()
    _forget_models()

    backfill.backfill_models(django_apps, None)

    first_row, second_row = (_rows(v).get() for v in (version, second))
    assert first_row.current_id == second_row.current_id
    assert ModelElement.objects.filter(uuid=meta.uuid).count() == 1


@pytest.mark.django_db
def test_backfill_gives_no_row_to_a_version_without_model_metadata():
    dataset = _dataset(_name("no-models"))
    version = _import(dataset, _csv(_name("no-models"), rows=_model("Person")))
    Metadata.objects.filter(metadata_version=version).delete()
    _forget_models()

    backfill.backfill_models(django_apps, None)

    assert not _rows(version).exists()


@pytest.mark.django_db
def test_backfill_gives_no_translation_row_for_a_missing_title():
    dataset = _dataset(_name("no-title"))
    version = _import(dataset, _csv(_name("no-title"), rows=_model("Person")))
    restore_legacy_metadata(version)
    _forget_models()

    backfill.backfill_models(django_apps, None)

    assert _translations(_rows(version).get().current) == {"title": {}, "description": {}}
    assert not ModelElement.objects.get(uuid=_rows(version).get().uuid).translations.exists()


def _matched_child(information_csv: str = IS_CSV, child_csv: str = CHILD_CSV) -> Version:
    """A child dataset whose base is an information system (its pin, spec 5.8). The system pins A, as the base tests do."""
    a = _import(_dataset(f"{GROUP}a"), A_CSV)
    information_system = _dataset(f"{GROUP}is", subclass=DCATResourceSubclass.INFORMATION_SYSTEM)
    is_version = _import(information_system, information_csv)
    _pin(is_version, a)
    child_dataset = _dataset(f"{GROUP}child", parent=information_system)
    child = _import(child_dataset, child_csv)
    pin_base(child, is_version)
    return child


def _write_back_of_the_first_copy(version: Version) -> dict:
    """The implied values of the document the base is linked to, written back as the job does (spec 6.5).

    The second copy of the build drops the inherited values (an open Spinta defect, see test_implied), so this is the
    part of the job that the implied values of the models depend on. Returns the linked document.
    """
    doc = adapter.copy(as_lt(render_manifest(version)), "simple", **lt_arguments(version))
    record_implied(version, _implied_by_index(doc))
    return doc


def _model_row(version: Version, name: str) -> VersionElement:
    return next(row for row in _rows(version) if row.current.name == f"{GROUP}child/{name}")


@pytest.mark.django_db
def test_model_without_given_visibility_gets_its_public_base_visibility_as_implied():
    child = _matched_child(child_csv=_replace(CHILD_CSV, "Country", "public", ""))

    _write_back_of_the_first_copy(child)

    row = _model_row(child, "Country")
    assert row.current.visibility == ""
    assert row.implied["visibility"] == "public"


@pytest.mark.django_db
def test_model_without_given_visibility_gets_its_private_base_visibility_as_implied():
    child = _matched_child(
        information_csv=_replace(IS_CSV, "Country", "public", "private"),
        child_csv=_replace(CHILD_CSV, "Country", "public", ""),
    )

    _write_back_of_the_first_copy(child)

    assert _model_row(child, "Country").implied["visibility"] == "private"


@pytest.mark.django_db
def test_model_with_a_given_visibility_keeps_it_whatever_its_base_says():
    child = _matched_child(
        information_csv=_replace(IS_CSV, "Country", "public", "public"),
        child_csv=_replace(CHILD_CSV, "Country", "public", "private"),
    )

    doc = _write_back_of_the_first_copy(child)

    row = _model_row(child, "Country")
    # A model is matched to its base whatever its visibility (spec 5.8).
    assert doc["model"][f"{GROUP}child/Country"]["implied"]["base"] == f"{GROUP}is/Country"
    assert row.current.visibility == "private"
    # The effective value is the given one, not the base's `public`.
    assert row.implied["visibility"] == "private"


@pytest.mark.django_db
def test_write_back_writes_the_implied_value_of_a_model_row_by_its_index():
    dataset = _dataset(_name("write-back"))
    version = _import(dataset, _csv(_name("write-back"), rows=_model("Person", title="Asmuo")))
    row = _rows(version).get()

    record_implied(version, {row.index: {"visibility": "protected"}})

    # The model has no given level and a `ref` (its key), so its implied level is the legacy default 4 (D-085).
    assert _rows(version).get().implied == {"visibility": "protected", "level": 4}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("visibility", "errors"),
    [("public", 1), ("package", 1), ("protected", 0), ("private", 0)],
)
def test_a_model_with_no_match_is_an_error_only_when_public_or_package(visibility, errors):
    child = _matched_child(child_csv=_replace(CHILD_CSV, "Town", "public", visibility))
    found = []

    adapter.copy(
        as_lt(render_manifest(child)),
        "simple",
        on_error=lambda error, _raised: found.append(error),
        **lt_arguments(child),
    )

    unmatched = [
        e for e in found if e["code"] == "DefaultBaseNotFound" and e["context"]["model"] == f"{GROUP}child/Town"
    ]
    assert len(unmatched) == errors


def _named(version: Version, name: str) -> VersionElement:
    """The model row of `version` whose name ends with `name`."""
    return next(row for row in _rows(version) if row.current.name.endswith(f"/{name}"))


def _distribution_uuid(version: Version, model_uuid: str) -> str:
    """The uuid of the resource the legacy model `model_uuid` is linked to in `version`, or "" for none."""
    model = _legacy_row(version, model_uuid)
    if model.distribution_id is None:
        return ""
    resource = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(DatasetDistribution),
        metadata_version=version,
        object_id=model.distribution_id,
    )
    return str(resource.uuid)


@pytest.mark.django_db
def test_import_stores_the_resource_a_model_is_linked_to():
    dataset = _dataset(_name("model-dist"))
    version = _import(dataset, _csv(_name("model-dist"), rows=[_resource("r1"), *_model("Person")]))

    row = _named(version, "Person")
    resource = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(DatasetDistribution), metadata_version=version
    )
    assert row.current.distribution_uuid == str(resource.uuid) == _distribution_uuid(version, row.uuid)


@pytest.mark.django_db
def test_a_model_with_no_resource_has_no_distribution_and_is_not_parameterized():
    dataset = _dataset(_name("model-none"))
    version = _import(dataset, _csv(_name("model-none"), rows=_model("Person")))

    element = _named(version, "Person").current
    assert (element.distribution_uuid, element.is_parameterized) == ("", False)


@pytest.mark.django_db
def test_a_model_linked_to_another_resource_follows_the_link():
    dataset = _dataset(_name("model-relink"))
    version = _import(dataset, _csv(_name("model-relink"), rows=[_resource("r1"), *_model("Person")]))
    row = _named(version, "Person")
    _import(dataset, _csv(_name("model-relink"), rows=[_resource("r2"), *_model("Person")]), version)

    element = ModelElement.objects.get(pk=_named(version, "Person").current_id)
    assert element.distribution_uuid == _distribution_uuid(version, row.uuid) != ""


@pytest.mark.django_db
def test_backfill_gives_the_model_row_its_resource_and_its_parameterized_flag():
    dataset = _dataset(_name("model-flags"))
    version = _import(dataset, _csv(_name("model-flags"), rows=[_resource("r1"), *_model("Person")]))
    row = _named(version, "Person")
    restore_legacy_metadata(version)
    Model.objects.filter(pk=_legacy_row(version, row.uuid).pk).update(is_parameterized=True)
    ModelElement.objects.update(distribution_uuid="", is_parameterized=False)

    flags.backfill_element_flags(django_apps, None)

    element = ModelElement.objects.get(pk=row.current_id)
    assert element.distribution_uuid == _distribution_uuid(version, row.uuid) != ""
    assert element.is_parameterized is True


def _release(version: Version) -> Version:
    Version.objects.filter(pk=version.pk).update(draft=False, major=1, minor=0, patch=0)
    version.refresh_from_db()
    return version


def _legacy_model(version: Version, short: str) -> Model:
    """The legacy model of `version` whose element row name ends with `short`, found by its element key."""
    return _legacy_row(version, _named(version, short).uuid)


def _legacy_property(version: Version, model: Model, name: str) -> Property:
    """The legacy property `name` of `model`, found by its element key."""
    key = next(
        row.uuid
        for row in _property_rows(version)
        if row.current.name == name and row.current.model_uuid == model.element_uuid
    )
    return Property.objects.get(metadata_version=version, element_uuid=key)


def _property_rows(version: Version) -> list[VersionElement]:
    return list(
        VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(PropertyElement), current_id__isnull=False
        )
    )


def _element_row_of(version: Version, uuid: str) -> VersionElement:
    return VersionElement.objects.get(version=version, element_type=_model_type(), uuid=uuid, current_id__isnull=False)


@pytest.mark.django_db
def test_model_create_writes_the_model_row_and_no_metadata_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-model-create")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Person")))

    form = app.get(reverse("model-create", args=[dataset.pk, version.pk])).forms["model-form"]
    form["name"] = "Place"
    form["title"] = "Vieta"
    form["description"] = "Aprašymas"
    form["source"] = "PLACE"
    form["level"] = 3
    form["is_parameterized"] = True
    form.submit()

    row = _named(version, "Place")
    legacy = _legacy_row(version, row.uuid)
    element = row.current
    assert row.kind == ChangeKind.MINOR
    assert element.name == f"{slug}/Place"
    assert legacy.element_uuid == row.uuid
    assert element.source == "PLACE"
    assert element.type == ""
    assert element.level_given == 3
    assert element.status == "develop"
    assert element.safe_translation_getter("title", any_language=True) == "Vieta"
    assert element.safe_translation_getter("description", any_language=True) == "Aprašymas"
    assert element.is_parameterized is True
    assert element.distribution_uuid == ""
    assert element.ref == ""


@pytest.mark.django_db
def test_model_update_writes_the_values_key_list_and_resource_to_the_model_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-model-update")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(
            slug,
            rows=[
                *_model("TestModel"),
                {"property": "prop1", "type": "integer"},
                {"property": "prop2", "type": "integer"},
                _resource("case"),
            ],
        ),
    )
    model = _legacy_model(version, "TestModel")
    prop1 = _legacy_property(version, model, "prop1")
    prop2 = _legacy_property(version, model, "prop2")
    resource_uuid = VersionElement.objects.get(
        version=version,
        element_type=ContentType.objects.get_for_model(DistributionElement),
        name="case",
        current_id__isnull=False,
    ).uuid
    resource = DatasetDistribution.objects.get(metadata_version=version, element_uuid=resource_uuid)

    form = app.get(reverse("model-update", args=[dataset.pk, version.pk, "TestModel"])).forms["model-form"]
    form["name"] = "UpdatedModel"
    form["title"] = "Atnaujintas"
    form["ref"].force_value([prop2.element_uuid, prop1.element_uuid])
    form["distribution"] = str(resource.pk)
    form["is_parameterized"] = True
    form.submit()

    row = _element_row_of(version, _named(version, "UpdatedModel").uuid)
    element = row.current
    assert element.name == f"{slug}/UpdatedModel"
    assert element.safe_translation_getter("title", any_language=True) == "Atnaujintas"
    assert element.ref == "prop2, prop1"
    assert element.distribution_uuid == resource_uuid
    assert element.is_parameterized is True


@pytest.mark.django_db
def test_model_update_forks_only_the_edited_model(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-model-fork")
    dataset = _dataset(slug)
    rows = _csv(slug, rows=[*_model("Person", title="Asmuo"), *_model("Place", title="Vieta")])
    released = _release(_import(dataset, rows))
    draft = create_draft(dataset)
    _import(dataset, rows, draft)  # the draft's legacy rows: the update view reads them
    person_uuid = _named(draft, "Person").uuid
    place_uuid = _named(draft, "Place").uuid
    person_before = _element_row_of(released, person_uuid).current_id
    place_before = _element_row_of(released, place_uuid).current_id

    form = app.get(reverse("model-update", args=[dataset.pk, draft.pk, "Person"])).forms["model-form"]
    form["title"] = "Asmuo keičiamas"
    form.submit()

    person = _element_row_of(draft, person_uuid)
    assert person.current_id != person_before
    assert person.current.safe_translation_getter("title", any_language=True) == "Asmuo keičiamas"
    assert person.kind == ChangeKind.PATCH
    assert "title" in person.change
    assert _element_row_of(draft, place_uuid).current_id == place_before
    assert _element_row_of(released, person_uuid).current_id == person_before


def _rename_rows() -> list[dict]:
    """A base `TBase` that `TModel` takes, and `TModel`'s property `rf1` that refers to `TBase`."""
    return [
        *_model("TBase"),
        {"base": "TBase", "ref": "id"},
        *_model("TModel"),
        {"property": "rf1", "type": "ref", "ref": "TBase[id]"},
    ]


def _current_of(version: Version, model: type, name: str | None = None):
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(model), current_id__isnull=False
    )
    return [row.current for row in rows if name is None or row.current.name == name]


@pytest.mark.django_db
def test_renaming_a_base_renames_the_base_row_and_the_reference_of_a_copy(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-model-rename-copy")
    dataset = _dataset(slug)
    released = _release(_import(dataset, _csv(slug, rows=_rename_rows())))
    draft = create_draft(dataset)

    form = app.get(reverse("model-update", args=[dataset.pk, draft.pk, "TBase"])).forms["model-form"]
    form["name"] = "TBaseR"
    form.submit()

    [base] = _current_of(draft, BaseElement)
    [ref] = _current_of(draft, PropertyElement, "rf1")
    assert base.name == f"{slug}/TBaseR"
    assert ref.ref == f"{slug}/TBaseR"
    [released_base] = _current_of(released, BaseElement)
    assert released_base.name == f"{slug}/TBase"


@pytest.mark.django_db
def test_renaming_a_base_renames_the_base_row_and_the_reference_of_a_draft_with_legacy_rows(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-model-rename-draft")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_rename_rows()))

    form = app.get(reverse("model-update", args=[dataset.pk, version.pk, "TBase"])).forms["model-form"]
    form["name"] = "TBaseR"
    form.submit()

    [base] = _current_of(version, BaseElement)
    [ref] = _current_of(version, PropertyElement, "rf1")
    legacy_base = Base.objects.get(metadata_version=version)
    assert base.name == str(legacy_base) == f"{slug}/TBaseR"
    assert ref.ref == f"{slug}/TBaseR"
