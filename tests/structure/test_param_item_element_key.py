"""A param item is written with no `Metadata` row, and its legacy `ParamItem` row is found by its element key (spec 6.9,
decided D-073, task 35-1-17 unit 02)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.helpers import restore_legacy_metadata
from tests.structure.test_dataset_header import _csv, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.test_param_element import (
    ACTIVE,
    INACTIVE,
    _item_rows,
    _owned,
    _param,
    _representative,
    _resource,
    _resource_uuid,
    _resource_with_param,
    _translations,
)
from vitrina.orgs.models import Representative
from vitrina.structure.models import Metadata, ParamItem, VersionElement
from vitrina.structure.services import param_uuid


def _item_metadata(version):
    return Metadata.objects.filter(content_type=ContentType.objects.get_for_model(ParamItem), metadata_version=version)


def _legacy_item_pks(version) -> list[int]:
    return list(ParamItem.objects.filter(metadata_version=version).order_by("pk").values_list("pk", flat=True))


def _element(version, prepare: str) -> VersionElement:
    """The current item row of `version` whose `prepare` is `prepare`."""
    return next(row for row in _item_rows(version) if row.current.prepare == prepare)


@pytest.mark.django_db
def test_import_writes_no_metadata_row_for_a_param_item_and_its_element_has_the_values():
    slug = _name("param-item-import")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_owned(*_param("lookup", ACTIVE))))

    assert not _item_metadata(version).exists()
    row = _element(version, '"ACTIVE"')
    element = row.current
    assert (element.name, element.uri, element.ref) == ("lookup", "dct:x", "lookup")
    assert (element.source, element.prepare, element.level_given) == ("src", '"ACTIVE"', 3)
    assert (element.status, element.access, element.visibility) == ("develop", "public", "")
    assert _translations(element) == {"title": {"lt": "Aktyvus"}, "description": {"lt": "Galioja"}}
    assert (row.previous_id, row.origin_id) == (None, version.pk)


@pytest.mark.django_db
def test_a_re_import_keeps_the_legacy_item_pks_and_writes_no_metadata_row_for_a_param_item():
    slug = _name("param-item-reimport")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_owned(*_param("lookup", ACTIVE, INACTIVE))))
    pks = _legacy_item_pks(version)

    _import(dataset, _csv(slug, rows=_owned(*_param("lookup", {**ACTIVE, "title": "Naujas"}, INACTIVE))), version)

    assert _legacy_item_pks(version) == pks
    assert not _item_metadata(version).exists()
    assert _translations(_element(version, '"ACTIVE"').current)["title"] == {"lt": "Naujas"}


@pytest.mark.django_db
def test_param_item_create_in_the_ui_writes_no_metadata_row_and_its_element_has_the_values(app: DjangoTestApp):
    """Guard: the UI create writes the element rows only (write_param), so it passes before and after the switch."""
    dataset = _dataset(_name("param-item-ui-create"))
    version = _import(dataset, _csv(_name("param-item-ui-create"), rows=[_resource("case")]))
    app.set_user(_representative(dataset, Representative.OPEN_DATA_MANAGER).user)

    form = app.get(reverse("param-create", args=[dataset.pk, version.pk, "case"])).forms["param-form"]
    form["name"] = "test"
    form["prepare"] = '"ONE"'
    form["source"] = "src"
    form["title"] = "Testas"
    form.submit()

    assert not _item_metadata(version).exists()
    row = _element(version, '"ONE"')
    assert (row.current.name, row.current.source, row.current.param_uuid) == (
        "test",
        "src",
        param_uuid(_resource_uuid(version), "test"),
    )
    assert _translations(row.current)["title"] == {"lt": "Testas"}


@pytest.mark.django_db
def test_param_item_update_in_the_ui_writes_no_metadata_row_and_its_element_has_the_new_values(app: DjangoTestApp):
    """Guard: the UI change writes the item row only (write_param), so it passes before and after the switch."""
    slug = _name("param-item-ui-update")
    dataset = _dataset(slug)
    version = _import(
        dataset, _csv(slug, rows=_resource_with_param("case", "test", {"prepare": '"ONE"', "title": "Vienas"}))
    )
    app.set_user(_representative(dataset, Representative.OPEN_DATA_COORDINATOR).user)
    metadata_before = list(_item_metadata(version).order_by("pk").values())

    form = app.get(reverse("param-update", args=[dataset.pk, version.pk, "case", "test"])).forms["param-form"]
    form["title"] = "Atnaujintas"
    form.submit()

    assert list(_item_metadata(version).order_by("pk").values()) == metadata_before
    assert _translations(_element(version, '"ONE"').current)["title"] == {"lt": "Atnaujintas"}


@pytest.mark.django_db
def test_the_next_import_finds_a_ui_created_param_item_by_its_element_key(app: DjangoTestApp):
    slug = _name("param-item-ui-key")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=[_resource("case")]))
    app.set_user(_representative(dataset, Representative.OPEN_DATA_MANAGER).user)
    form = app.get(reverse("param-create", args=[dataset.pk, version.pk, "case"])).forms["param-form"]
    form["name"] = "test"
    form["prepare"] = '"ONE"'
    form.submit()
    uuid = _element(version, '"ONE"').uuid

    _import(
        dataset, _csv(slug, rows=_resource_with_param("case", "test", {"prepare": '"ONE"', "title": "Naujas"})), version
    )

    item = ParamItem.objects.get(metadata_version=version, element_uuid=uuid)
    assert str(item) == "test"
    assert _translations(_element(version, '"ONE"').current)["title"] == {"lt": "Naujas"}
    assert not _item_metadata(version).exists()


@pytest.mark.django_db
def test_backfill_gives_a_legacy_param_item_the_uuid_of_its_metadata_row_in_its_version():
    backfill = importlib.import_module("vitrina.structure.migrations.0061_param_item_element_uuid_backfill")
    slug = _name("param-item-backfill")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_owned(*_param("lookup", ACTIVE, INACTIVE))))
    # The state before the stop: each item has its `Metadata` row in the version, and no key yet.
    restore_legacy_metadata(version)
    items = {meta.object_id: meta.uuid for meta in _item_metadata(version)}
    assert len(items) == 2
    orphan = ParamItem.objects.create(metadata_version=version)
    other = Metadata.objects.create(
        dataset=dataset,
        uuid="other-version-uuid",
        content_type=ContentType.objects.get_for_model(ParamItem),
        object_id=orphan.pk,
        metadata_version=None,
        version=1,
    )
    ParamItem.objects.filter(metadata_version=version).update(element_uuid="")

    backfill.backfill_element_uuid(django_apps, None)

    for pk, uuid in items.items():
        assert ParamItem.objects.get(pk=pk).element_uuid == uuid
    assert ParamItem.objects.get(pk=orphan.pk).element_uuid == ""
    assert Metadata.objects.filter(pk=other.pk).exists()
    assert _item_metadata(version).count() == len(items)
