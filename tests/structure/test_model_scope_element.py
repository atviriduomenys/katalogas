"""The scope row of a model: dual write, the parent model, the removal, the render, the index and the backfill (spec 6.2,
6.5, 6.8 Phase 3; task 33)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.helpers import as_lt
from tests.structure.helpers import restore_legacy_metadata
from vitrina.structure import ChangeKind, views
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import (
    ModelElement,
    ModelScope,
    ModelScopeElement,
    Metadata,
    Version,
    VersionElement,
)
from vitrina.structure.services import create_draft, edit_element
from vitrina.users.factories import UserFactory

backfill = importlib.import_module("vitrina.structure.migrations.0047_model_scope_element_backfill")

MODEL_ID = "5c1e0a8e-2222-4a6b-8f7a-000000000002"
SCOPE_ID = "5c1e0a8e-2222-4a6b-8f7a-000000000001"


def _scope(ref: str, **cells) -> dict:
    """A scope row, as the table writes it: it applies to the model before it."""
    return {"type": "scope", "ref": ref, "prepare": "select(id)", **cells}


def _scoped(name: str, *scopes: dict, **cells) -> list[dict]:
    """A model row with its scope rows, before its key property, as the table writes them."""
    model_row, key = _model(name, **cells)
    return [model_row, *scopes, key]


def _scope_type() -> ContentType:
    return ContentType.objects.get_for_model(ModelScopeElement)


def _rows(version: Version):
    return VersionElement.objects.filter(version=version, element_type=_scope_type(), current_id__isnull=False)


def _model_rows(version: Version):
    return VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(ModelElement), current_id__isnull=False
    )


def _model_uuid(version: Version, dataset_name: str, name: str) -> str:
    [row] = [row for row in _model_rows(version) if row.current.name == f"{dataset_name}/{name}"]
    return row.uuid


def _legacy_scopes(version: Version) -> list[Metadata]:
    return list(
        Metadata.objects.filter(content_type=ContentType.objects.get_for_model(ModelScope), metadata_version=version)
    )


def _translations(element: ModelScopeElement) -> dict[str, dict[str, str]]:
    rows = element.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


def _forget_scopes() -> None:
    """Makes the scope rows look like old ones: none, as before the import wrote them."""
    VersionElement.objects.filter(element_type=_scope_type()).delete()
    ModelScopeElement.objects.all().delete()


@pytest.fixture
def no_name_indexes():
    """0047 writes its rows before the name copies exist (migration 0053), so the partial indexes are dropped here."""
    with connection.cursor() as cursor:
        cursor.execute("DROP INDEX IF EXISTS version_element_dist_name_uniq")
        cursor.execute("DROP INDEX IF EXISTS version_element_scope_name_uniq")


def _released(version: Version) -> Version:
    Version.objects.filter(pk=version.pk).update(draft=False, major=1, minor=0, patch=0)
    version.refresh_from_db()
    return version


@pytest.mark.django_db
def test_import_writes_one_metadata_row_and_one_scope_row_with_the_same_content():
    dataset = _dataset(_name("scope-dual"))
    version = _import(
        dataset,
        _csv(
            _name("scope-dual"),
            rows=_scoped("Country", _scope("ids", title="Identifikatoriai", description="Aprašymas", access="public")),
        ),
    )

    [meta] = _legacy_scopes(version)
    [row] = _rows(version)
    element = row.current
    assert element.uuid == meta.uuid == row.uuid
    assert (element.name, element.ref) == (meta.name, meta.ref) == ("ids", "ids")
    assert element.prepare == meta.prepare == "select(id)"
    assert (element.access, meta.access) == ("public", 2)
    assert _translations(element) == {"title": {"lt": "Identifikatoriai"}, "description": {"lt": "Aprašymas"}}
    assert element.model_uuid == _model_uuid(version, _name("scope-dual"), "Country")
    assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)
    assert row.index is not None


@pytest.mark.django_db
def test_a_scope_that_the_import_replaces_is_removed_from_the_draft():
    dataset = _dataset(_name("scope-replaced"))
    version = _import(dataset, _csv(_name("scope-replaced"), rows=_scoped("Country", _scope("ids"))))
    assert _rows(version).count() == 1

    _import(dataset, _csv(_name("scope-replaced"), rows=_scoped("Country", _scope("codes"))), version)

    [row] = _rows(version)
    assert row.current.ref == "codes"
    assert [meta.ref for meta in _legacy_scopes(version)] == ["codes"]


@pytest.mark.django_db
def test_a_model_with_no_scope_in_the_import_has_no_scope_row():
    dataset = _dataset(_name("scope-none"))
    version = _import(dataset, _csv(_name("scope-none"), rows=_scoped("Country", _scope("ids"))))
    assert _rows(version).count() == 1

    _import(dataset, _csv(_name("scope-none"), rows=_model("Country")), version)

    assert not _rows(version).exists()


@pytest.mark.django_db
def test_a_model_that_is_no_longer_in_the_import_takes_its_scope_row_with_it():
    dataset = _dataset(_name("scope-model-removed"))
    version = _import(dataset, _csv(_name("scope-model-removed"), rows=_scoped("Country", _scope("ids"))))
    assert _rows(version).count() == 1

    _import(dataset, _csv(_name("scope-model-removed"), rows=_scoped("Place", _scope("ids"))), version)

    [row] = _rows(version)
    assert row.current.model_uuid == _model_uuid(version, _name("scope-model-removed"), "Place")


@pytest.mark.django_db
def test_render_keeps_the_scope_of_its_model():
    dataset = _dataset(_name("scope-render"))
    version = _import(
        dataset,
        _csv(_name("scope-render"), rows=_scoped("Country", _scope("ids", title="Identifikatoriai"))),
    )
    [row] = _rows(version)

    doc = as_lt(render_manifest(version))

    [path] = [key for key in doc["scope"] if key.endswith("/Country/ids")]
    scope = doc["scope"][path]
    assert scope["given"] == {"id": row.uuid, "prepare": "select(id)", "title": "Identifikatoriai"}
    assert scope["parent"] == {"type": "model", "path": f"{_name('scope-render')}/Country"}
    assert f"{_name('scope-render')}/Country" in doc["model"]


@pytest.mark.django_db
def test_render_reads_the_scope_from_the_scope_row():
    """The scope comes from `ModelScopeElement`: a change there shows."""
    dataset = _dataset(_name("scope-reader"))
    version = _import(dataset, _csv(_name("scope-reader"), rows=_scoped("Country", _scope("ids"))))
    [row] = _rows(version)
    edit_element(version, row.uuid, {"prepare": "select(code)"})

    doc = as_lt(render_manifest(version))

    [path] = [key for key in doc["scope"] if key.endswith("/Country/ids")]
    assert doc["scope"][path]["given"]["prepare"] == "select(code)"


@pytest.mark.django_db
def test_the_index_of_a_scope_is_the_index_the_document_gives_it():
    dataset = _dataset(_name("scope-index"))
    version = _import(
        dataset,
        _csv(
            _name("scope-index"),
            prefixes=2,
            rows=[*_scoped("Country", _scope("ids")), *_scoped("Place", _scope("codes"))],
        ),
    )

    doc = as_lt(render_manifest(version))

    for ref in ("ids", "codes"):
        [path] = [key for key in doc["scope"] if key.endswith(f"/{ref}")]
        [row] = [row for row in _rows(version) if row.current.ref == ref]
        assert row.index == doc["scope"][path]["index"]
    stored = [r.index for r in VersionElement.objects.filter(version=version, current_id__isnull=False)]
    own = [index for index in stored if index is not None]
    assert len(set(own)) == len(own)


@pytest.mark.django_db
def test_backfill_gives_the_scope_row_its_content_and_a_unique_index(no_name_indexes):
    dataset = _dataset(_name("scope-backfill"))
    version = _import(
        dataset,
        _csv(
            _name("scope-backfill"),
            prefixes=2,
            rows=[
                *_scoped("Country", _scope("ids", title="Identifikatoriai", access="open"), _scope("codes")),
                *_scoped("Place", _scope("ids", description="Aprašymas")),
            ],
        ),
    )

    def content(row: VersionElement) -> tuple:
        element = row.current
        return (
            element.name,
            element.uri,
            element.model_uuid,
            element.ref,
            element.prepare,
            element.level_given,
            element.access,
            _translations(element),
        )

    imported = {row.uuid: content(row) for row in _rows(version)}
    assert len(imported) == 3
    restore_legacy_metadata(version)
    _forget_scopes()

    backfill.backfill_scopes(django_apps, None)

    rows = list(_rows(version))
    assert {row.uuid: content(row) for row in rows} == imported
    assert all((row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk) for row in rows)
    own = list(VersionElement.objects.filter(version=version, current_id__isnull=False).exclude(index=None))
    assert len({row.index for row in own}) == len(own)


@pytest.mark.django_db
def test_backfill_shares_one_variation_between_versions_with_the_same_content():
    """Two drafts of one file, with the same uuids (the file's `id` cells), have the same scope variation."""
    dataset = _dataset(_name("scope-shared-version"))
    csv = _csv(
        _name("scope-shared-version"),
        rows=_scoped("Country", _scope("ids", id=SCOPE_ID, title="Pavadinimas"), id=MODEL_ID),
    )
    version = _import(dataset, csv)
    _released(version)
    second = create_draft(dataset, version)
    _import(dataset, csv, second)
    restore_legacy_metadata(version)
    restore_legacy_metadata(second)
    _forget_scopes()

    backfill.backfill_scopes(django_apps, None)

    first_row, second_row = (_rows(v).get() for v in (version, second))
    assert first_row.current_id == second_row.current_id
    assert ModelScopeElement.objects.count() == 1


@pytest.mark.django_db
def test_backfill_gives_no_row_to_a_scope_whose_model_has_no_row_in_the_version():
    dataset = _dataset(_name("scope-orphan"))
    version = _import(dataset, _csv(_name("scope-orphan"), rows=_scoped("Country", _scope("ids"))))
    VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(ModelElement)
    ).delete()
    _forget_scopes()

    backfill.backfill_scopes(django_apps, None)

    assert not _rows(version).exists()


def test_the_legacy_scope_model_link_is_nullable_for_rows_the_new_code_writes():
    assert ModelScope._meta.get_field("model").null
    assert ModelScopeElement._meta.get_field("model_uuid").blank


def _current_id(version: Version, uuid: str, element_type: ContentType) -> int:
    return VersionElement.objects.get(version=version, element_type=element_type, uuid=uuid).current_id


@pytest.mark.django_db
def test_scope_create_writes_the_scope_row_beside_the_metadata_row(app: DjangoTestApp):
    """Guard: the UI add writes the scope row in the draft at the start (D-013)."""
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-scope-create")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Country", title="Šalis")))

    form = app.get(reverse("model-scope-create", args=[dataset.pk, version.pk, "Country"])).forms["property-form"]
    form["ref"] = "ids"
    form["prepare"] = "select(id)"
    form["title"] = "Identifikatoriai"
    form["description"] = "Aprašymas"
    form.submit()

    [meta] = _legacy_scopes(version)
    [row] = _rows(version)
    element = row.current
    assert element.uuid == meta.uuid == row.uuid
    assert (element.name, element.ref, meta.ref) == ("ids", "ids", "ids")
    assert element.prepare == meta.prepare == "select(id)"
    assert element.level_given == meta.level_given
    assert _translations(element) == {"title": {"lt": "Identifikatoriai"}, "description": {"lt": "Aprašymas"}}
    assert element.model_uuid == _model_uuid(version, slug, "Country")
    assert (row.previous_id, row.kind, row.origin_id) == (None, ChangeKind.MINOR, version.pk)


@pytest.mark.django_db
def test_scope_create_is_one_transaction_with_its_element_row(app: DjangoTestApp, monkeypatch):
    """Guard: a failure after the scope row leaves no scope row, as the request is one transaction (django-reversion middleware)."""
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-scope-atomic")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Country", title="Šalis")))
    real = views.add_element

    def fail_after_the_row(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("after the element row")

    monkeypatch.setattr(views, "add_element", fail_after_the_row)
    form = app.get(reverse("model-scope-create", args=[dataset.pk, version.pk, "Country"])).forms["property-form"]
    form["ref"] = "ids"
    form["prepare"] = "select(id)"
    with pytest.raises(RuntimeError, match="after the element row"):
        form.submit()

    assert _legacy_scopes(version) == []
    assert not ModelScope.objects.filter(metadata_version=version).exists()
    assert _rows(version).count() == 0


@pytest.mark.django_db
def test_scope_update_writes_the_scope_row_and_forks_only_the_scope(app: DjangoTestApp):
    """Guard: the UI change writes the scope row, and forks the scope only, not its model (D-013)."""
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-scope-update")
    dataset = _dataset(slug)
    rows = _csv(slug, rows=_scoped("Country", _scope("ids", title="Identifikatoriai")))
    released = _released(_import(dataset, rows))
    draft = create_draft(dataset, released)
    _import(dataset, rows, draft)  # the draft's legacy rows: the update view reads them
    [scope] = _rows(draft)
    model_uuid = _model_uuid(draft, slug, "Country")
    before = {
        "scope": _current_id(released, scope.uuid, _scope_type()),
        "model": _current_id(released, model_uuid, ContentType.objects.get_for_model(ModelElement)),
    }

    form = app.get(reverse("model-scope-update", args=[dataset.pk, draft.pk, "Country", "ids"])).forms["property-form"]
    form["title"] = "Pakeistas"
    form["prepare"] = "select(code)"
    form.submit()

    row = _rows(draft).get(uuid=scope.uuid)
    meta = Metadata.objects.get(uuid=scope.uuid, metadata_version=draft)
    assert _translations(row.current)["title"] == {"lt": "Pakeistas"} == {"lt": meta.title}
    assert row.current.prepare == meta.prepare == "select(code)"
    assert row.kind == ChangeKind.PATCH and {"title", "prepare"} <= set(row.change)
    assert _current_id(released, scope.uuid, _scope_type()) == before["scope"]
    assert _current_id(draft, scope.uuid, _scope_type()) != before["scope"]
    assert _current_id(draft, model_uuid, ContentType.objects.get_for_model(ModelElement)) == before["model"]
