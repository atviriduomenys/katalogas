"""An enum item is written with no `Metadata` row, and its legacy `EnumItem` row is found by its element key (spec 6.9,
decided D-072, task 35-1-17 unit 01)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.helpers import restore_legacy_metadata
from tests.structure.test_dataset_header import _csv, _name
from tests.structure.test_enum_element import (
    ACTIVE,
    INACTIVE,
    _enum_property_rows,
    _item_rows,
    _released,
    _translations,
)
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.structure.models import EnumItem, Metadata, VersionElement
from vitrina.structure.services import create_draft
from vitrina.users.factories import UserFactory


def _item_metadata(version):
    return Metadata.objects.filter(content_type=ContentType.objects.get_for_model(EnumItem), metadata_version=version)


def _legacy_item_pks(version) -> list[int]:
    return list(EnumItem.objects.filter(metadata_version=version).order_by("pk").values_list("pk", flat=True))


def _element(version, prepare: str) -> VersionElement:
    """The current item row of `version` whose `prepare` is `prepare`."""
    return next(row for row in _item_rows(version) if row.current.prepare == prepare)


@pytest.mark.django_db
def test_import_writes_no_metadata_row_for_an_enum_item_and_its_element_has_the_values():
    slug = _name("enum-item-import")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_enum_property_rows("kind", ACTIVE)))

    assert not _item_metadata(version).exists()
    row = _element(version, '"ACTIVE"')
    element = row.current
    assert (element.source, element.prepare, element.level_given) == ("src", '"ACTIVE"', 3)
    assert (element.status, element.access, element.visibility) == ("completed", "public", "public")
    assert element.eli == "https://a.example/law"
    assert _translations(element) == {"title": {"lt": "Aktyvus"}, "description": {"lt": "Galioja"}}
    assert (row.previous_id, row.origin_id) == (None, version.pk)


@pytest.mark.django_db
def test_a_re_import_keeps_the_legacy_item_pks_and_writes_no_metadata_row_for_an_enum_item():
    slug = _name("enum-item-reimport")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_enum_property_rows("kind", ACTIVE, INACTIVE)))
    pks = _legacy_item_pks(version)

    _import(dataset, _csv(slug, rows=_enum_property_rows("kind", {**ACTIVE, "title": "Naujas"}, INACTIVE)), version)

    assert _legacy_item_pks(version) == pks
    assert not _item_metadata(version).exists()
    assert _translations(_element(version, '"ACTIVE"').current)["title"] == {"lt": "Naujas"}


@pytest.mark.django_db
def test_enum_item_create_in_the_ui_writes_no_metadata_row_and_its_legacy_row_has_the_element_key(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("enum-item-ui-create")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_enum_property_rows("kind", ACTIVE)))

    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, "Person", "kind"])).forms["enum-form"]
    form["value"] = '"NEW"'
    form["source"] = "NEW"
    form.submit()

    assert not _item_metadata(version).filter(prepare='"NEW"').exists()
    row = _element(version, '"NEW"')
    legacy = EnumItem.objects.get(metadata_version=version, element_uuid=row.uuid)
    assert (row.current.source, row.current.prepare) == ("NEW", '"NEW"')
    assert str(legacy) == '"NEW"'


@pytest.mark.django_db
def test_the_next_import_and_the_next_edit_find_a_ui_created_enum_item_by_its_key(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("enum-item-ui-key")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_enum_property_rows("kind", ACTIVE)))
    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, "Person", "kind"])).forms["enum-form"]
    form["value"] = '"NEW"'
    form.submit()
    uuid = _element(version, '"NEW"').uuid
    pk = EnumItem.objects.get(metadata_version=version, element_uuid=uuid).pk

    _import(
        dataset, _csv(slug, rows=_enum_property_rows("kind", ACTIVE, {"prepare": '"NEW"', "title": "Naujas"})), version
    )

    assert EnumItem.objects.get(metadata_version=version, element_uuid=uuid).pk == pk
    assert _translations(_element(version, '"NEW"').current)["title"] == {"lt": "Naujas"}
    assert not _item_metadata(version).exists()


@pytest.mark.django_db
def test_enum_item_update_in_the_ui_writes_no_metadata_row_and_keeps_the_legacy_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("enum-item-ui-update")
    dataset = _dataset(slug)
    rows = _csv(slug, rows=_enum_property_rows("kind", ACTIVE, INACTIVE))
    released = _released(_import(dataset, rows))
    draft = create_draft(dataset, released)
    _import(dataset, rows, draft)
    metadata_before = list(_item_metadata(draft).order_by("pk").values())
    pks = _legacy_item_pks(draft)
    active = _element(draft, '"ACTIVE"').uuid

    form = app.get(reverse("enum-update", args=[dataset.pk, draft.pk, "Person", "kind", active])).forms["enum-form"]
    form["title"] = "Pakeistas"
    form.submit()

    assert list(_item_metadata(draft).order_by("pk").values()) == metadata_before
    assert _translations(_element(draft, '"ACTIVE"').current)["title"] == {"lt": "Pakeistas"}
    assert _legacy_item_pks(draft) == pks


@pytest.mark.django_db
def test_enum_item_update_of_a_pre_switch_item_writes_no_metadata_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("enum-item-pre-switch")
    dataset = _dataset(slug)
    rows = _csv(slug, rows=_enum_property_rows("kind", ACTIVE, INACTIVE))
    released = _released(_import(dataset, rows))
    draft = create_draft(dataset, released)
    _import(dataset, rows, draft)
    restore_legacy_metadata(draft)  # the item's `Metadata` row, as the import wrote it before the stop
    metadata_before = list(_item_metadata(draft).order_by("pk").values())
    active = _element(draft, '"ACTIVE"').uuid

    form = app.get(reverse("enum-update", args=[dataset.pk, draft.pk, "Person", "kind", active])).forms["enum-form"]
    form["title"] = "Pakeistas"
    form.submit()

    assert list(_item_metadata(draft).order_by("pk").values()) == metadata_before
    assert _translations(_element(draft, '"ACTIVE"').current)["title"] == {"lt": "Pakeistas"}


@pytest.mark.django_db
def test_enum_item_delete_in_the_ui_removes_the_legacy_row_and_the_element_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("enum-item-ui-delete")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_enum_property_rows("kind", ACTIVE, INACTIVE)))
    pks = _legacy_item_pks(version)
    inactive = _element(version, '"INACTIVE"').uuid

    app.get(reverse("enum-delete", args=[dataset.pk, version.pk, "Person", "kind", inactive])).forms[
        "delete-form"
    ].submit()

    assert not _item_rows(version).filter(uuid=inactive).exists()
    assert len(_legacy_item_pks(version)) == len(pks) - 1


@pytest.mark.django_db
def test_backfill_gives_a_legacy_enum_item_the_uuid_of_its_metadata_row_in_its_version():
    backfill = importlib.import_module("vitrina.structure.migrations.0059_enum_item_element_uuid_backfill")
    slug = _name("enum-item-backfill")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_enum_property_rows("kind", ACTIVE, INACTIVE)))
    # The state before the stop: each item has its `Metadata` row in the version, and no key yet.
    items = {meta.object_id: meta.uuid for meta in _item_metadata(version)}
    orphan = EnumItem.objects.create(metadata_version=version)
    other = Metadata.objects.create(
        dataset=dataset,
        uuid="other-version-uuid",
        content_type=ContentType.objects.get_for_model(EnumItem),
        object_id=orphan.pk,
        metadata_version=None,
        version=1,
    )
    EnumItem.objects.filter(metadata_version=version).update(element_uuid="")

    backfill.backfill_element_uuid(django_apps, None)

    for pk, uuid in items.items():
        assert EnumItem.objects.get(pk=pk).element_uuid == uuid
    assert EnumItem.objects.get(pk=orphan.pk).element_uuid == ""
    assert Metadata.objects.filter(pk=other.pk).exists()
    assert _item_metadata(version).count() == len(items)
