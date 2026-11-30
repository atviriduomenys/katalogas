"""The param rows of a version: dual write, the owner of a param, the reader, the fork, the removal, the index and the
backfill (spec 6.2, 6.3, 6.5, 6.8 Phase 3, 6.9; task 30)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from tests.structure.test_dataset_header import _csv, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.helpers import as_lt
from vitrina.resources.models import DatasetDistribution
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import (
    DatasetHeader,
    Metadata,
    ModelElement,
    Param,
    ParamElement,
    ParamItem,
    ParamItemElement,
    Version,
    VersionElement,
)
from vitrina.structure.services import create_draft, edit_element, param_uuid

backfill = importlib.import_module("vitrina.structure.migrations.0041_param_element_backfill")

# The cells the reader takes for a param item (`_read_param`). Its status is the default, and it has no visibility or eli.
ACTIVE = {
    "prepare": '"ACTIVE"',
    "title": "Aktyvus",
    "description": "Galioja",
    "source": "src",
    "level": "3",
    "access": "public",
    "uri": "dct:x",
}
INACTIVE = {"prepare": '"INACTIVE"', "title": "Neaktyvus"}
SMALL = {"prepare": '"SMALL"', "title": "Mažas"}


def _param(name: str, *items: dict) -> list[dict]:
    """The rows of a param, as the table writes them: the first row names the param and gives its `param` type."""
    first, *rest = items
    return [{"type": "param", "ref": name, **first}, *rest]


def _model_with_param(name: str, param: str, *items: dict) -> list[dict]:
    """A model with one param, the param before the model's property, so the param is the model's."""
    return [
        {"model": name, "ref": "id", "title": "A"},
        *_param(param, *items),
        {"property": "id", "type": "integer", "count": "5"},
    ]


def _resource_with_param(name: str, param: str, *items: dict) -> list[dict]:
    """A resource with one param, the param right after the resource row, so the param is the resource's."""
    return [
        {"resource": name, "type": "xml", "source": f"https://example.com/{name}", "prepare": "http(body: xml)"},
        *_param(param, *items),
    ]


def _item_type() -> ContentType:
    return ContentType.objects.get_for_model(ParamItemElement)


def _param_type() -> ContentType:
    return ContentType.objects.get_for_model(ParamElement)


def _item_rows(version: Version):
    return VersionElement.objects.filter(version=version, element_type=_item_type(), current_id__isnull=False)


def _param_rows(version: Version):
    return VersionElement.objects.filter(version=version, element_type=_param_type(), current_id__isnull=False)


def _item_row(version: Version, prepare: str) -> VersionElement:
    """The item row of the item whose `prepare` cell is `prepare`, as the table writes it."""
    meta = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(ParamItem), metadata_version=version, prepare=prepare
    )
    return _item_rows(version).get(uuid=meta.uuid)


def _header_uuid(version: Version) -> str:
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    ).uuid


def _model_uuid(version: Version) -> str:
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(ModelElement), current_id__isnull=False
    ).uuid


def _resource_uuid(version: Version) -> str:
    return Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(DatasetDistribution), metadata_version=version
    ).uuid


def _translations(element: ParamItemElement) -> dict[str, dict[str, str]]:
    rows = element.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


def _forget_params() -> None:
    """Makes the param rows look like old ones: none, as before the import wrote them."""
    VersionElement.objects.filter(element_type__in=[_item_type(), _param_type()]).delete()
    ParamItemElement.objects.all().delete()
    ParamElement.objects.all().delete()


def _released(version: Version) -> Version:
    Version.objects.filter(pk=version.pk).update(
        draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0
    )
    version.refresh_from_db()
    return version


def _current_id(version: Version, element_type: ContentType, uuid: str) -> int:
    return VersionElement.objects.get(version=version, element_type=element_type, uuid=uuid).current_id


def _copy_legacy_params(version: Version, second: Version) -> None:
    """The rows and the legacy param rows of `version`, again in `second`, as a draft copy has them (new pks for the legacy)."""
    for row in VersionElement.objects.filter(version=version, current_id__isnull=False):
        VersionElement.objects.create(
            version=second,
            element_type_id=row.element_type_id,
            uuid=row.uuid,
            current_id=row.current_id,
            origin_id=row.origin_id,
            index=row.index,
        )
    item_ct = ContentType.objects.get_for_model(ParamItem)
    for meta in Metadata.objects.filter(metadata_version=version).exclude(content_type=item_ct):
        meta.pk = None
        meta.metadata_version = second
        meta.save()
    for param in Param.objects.filter(metadata_version=version):
        copy = Param.objects.create(
            name=param.name, content_type_id=param.content_type_id, object_id=param.object_id, metadata_version=second
        )
        for item in ParamItem.objects.filter(param=param, metadata_version=version):
            copy_item = ParamItem.objects.create(param=copy, metadata_version=second)
            for meta in Metadata.objects.filter(content_type=item_ct, object_id=item.pk, metadata_version=version):
                meta.pk = None
                meta.object_id = copy_item.pk
                meta.metadata_version = second
                meta.save()


@pytest.mark.django_db
def test_import_writes_one_metadata_row_and_one_item_row_with_the_same_content():
    dataset = _dataset(_name("param-dual"))
    version = _import(dataset, _csv(_name("param-dual"), rows=[*_param("lookup", ACTIVE)]))

    meta = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(ParamItem), metadata_version=version, prepare='"ACTIVE"'
    )
    row = _item_row(version, '"ACTIVE"')
    element = row.current
    assert element.uuid == meta.uuid == row.uuid
    assert (element.name, element.uri, element.ref) == (meta.name, meta.uri, meta.ref) == ("lookup", "dct:x", "lookup")
    assert (
        (element.source, element.prepare, element.level_given)
        == (meta.source, meta.prepare, meta.level_given)
        == ("src", '"ACTIVE"', 3)
    )
    assert (element.status, element.access, element.visibility) == (meta.status.codename, "public", "")
    assert (meta.access, meta.status.codename, meta.visibility) == (2, "develop", None)
    assert (element.eli, meta.eli) == ("", "")
    assert (element.count, meta.count) == (None, None)
    assert _translations(element) == {"title": {"lt": "Aktyvus"}, "description": {"lt": "Galioja"}}
    assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)


@pytest.mark.django_db
def test_a_dataset_param_is_one_param_owned_by_the_header():
    dataset = _dataset(_name("param-header"))
    version = _import(dataset, _csv(_name("param-header"), rows=[*_param("lookup", ACTIVE, INACTIVE)]))

    [row] = _param_rows(version)
    assert row.current.name == "lookup"
    assert row.current.owner_uuid == _header_uuid(version)
    assert row.uuid == param_uuid(_header_uuid(version), "lookup")
    assert {item.current.param_uuid for item in _item_rows(version)} == {row.uuid}
    assert _item_rows(version).count() == 2


@pytest.mark.django_db
def test_a_model_param_is_owned_by_its_model_and_a_resource_param_by_its_resource():
    model_dataset = _dataset(_name("param-model"))
    model_version = _import(
        model_dataset, _csv(_name("param-model"), rows=_model_with_param("Person", "lookup", ACTIVE))
    )
    resource_dataset = _dataset(_name("param-resource"))
    resource_version = _import(
        resource_dataset,
        _csv(_name("param-resource"), rows=_resource_with_param("case", "result", {"prepare": "body()"})),
    )

    [model_row] = _param_rows(model_version)
    assert model_row.current.owner_uuid == _model_uuid(model_version)
    [resource_row] = _param_rows(resource_version)
    assert resource_row.current.owner_uuid == _resource_uuid(resource_version)
    assert resource_row.current.name == "result"


@pytest.mark.django_db
def test_render_reads_the_item_content_from_the_item_row():
    """A change of the item row shows in the document, and the Metadata row is not read for it."""
    dataset = _dataset(_name("param-reader"))
    version = _import(dataset, _csv(_name("param-reader"), rows=[*_param("lookup", ACTIVE)]))
    edit_element(version, _item_row(version, '"ACTIVE"').uuid, {"title": {"lt": "Pakeistas"}})

    doc = as_lt(render_manifest(version))

    [path] = [key for key in doc["param"] if key.endswith("/lookup")]
    assert doc["param"][path]["given"]["title"] == "Pakeistas"
    assert doc["param"][path]["given"]["type"] == "param"
    meta = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(ParamItem), metadata_version=version, prepare='"ACTIVE"'
    )
    assert meta.title == "Aktyvus"


@pytest.mark.django_db
def test_editing_one_item_forks_only_that_item_not_its_param_or_its_siblings():
    dataset = _dataset(_name("param-fork"))
    version = _import(dataset, _csv(_name("param-fork"), rows=[*_param("lookup", ACTIVE, INACTIVE)]))
    _released(version)
    draft = create_draft(dataset, version)
    [param_row] = _param_rows(version)
    active = _item_row(version, '"ACTIVE"').uuid
    inactive = _item_row(version, '"INACTIVE"').uuid
    before = {
        "param": _current_id(version, _param_type(), param_row.uuid),
        "active": _current_id(version, _item_type(), active),
        "inactive": _current_id(version, _item_type(), inactive),
    }
    assert _current_id(draft, _param_type(), param_row.uuid) == before["param"]

    edit_element(draft, active, {"title": {"lt": "Naujas"}})

    assert _current_id(draft, _item_type(), active) != before["active"]
    assert _current_id(version, _item_type(), active) == before["active"]
    assert _current_id(draft, _param_type(), param_row.uuid) == before["param"]
    assert _current_id(draft, _item_type(), inactive) == before["inactive"]


@pytest.mark.django_db
def test_an_item_that_is_no_longer_in_the_import_is_removed_from_the_draft():
    dataset = _dataset(_name("param-removed"))
    version = _import(dataset, _csv(_name("param-removed"), rows=[*_param("lookup", ACTIVE, INACTIVE)]))
    assert {row.current.prepare for row in _item_rows(version)} == {'"ACTIVE"', '"INACTIVE"'}

    _import(dataset, _csv(_name("param-removed"), rows=[*_param("lookup", ACTIVE)]), version)

    assert {row.current.prepare for row in _item_rows(version)} == {'"ACTIVE"'}
    assert Metadata.objects.filter(metadata_version=version, prepare='"INACTIVE"').exists() is False


@pytest.mark.django_db
def test_a_param_that_is_no_longer_in_the_import_is_removed_with_its_items():
    dataset = _dataset(_name("param-list-removed"))
    version = _import(
        dataset,
        _csv(_name("param-list-removed"), rows=[*_param("lookup", ACTIVE), *_param("other", SMALL)]),
    )
    assert {row.current.name for row in _param_rows(version)} == {"lookup", "other"}

    _import(dataset, _csv(_name("param-list-removed"), rows=[*_param("lookup", ACTIVE)]), version)

    assert {row.current.name for row in _param_rows(version)} == {"lookup"}
    assert {row.current.prepare for row in _item_rows(version)} == {'"ACTIVE"'}


@pytest.mark.django_db
def test_the_params_of_a_model_that_is_no_longer_in_the_import_are_removed_with_it():
    dataset = _dataset(_name("param-model-removed"))
    version = _import(dataset, _csv(_name("param-model-removed"), rows=_model_with_param("Person", "lookup", ACTIVE)))
    assert _param_rows(version).count() == 1

    _import(dataset, _csv(_name("param-model-removed"), rows=_model_with_param("Place", "other", SMALL)), version)

    assert {row.current.name for row in _param_rows(version)} == {"other"}
    assert {row.current.prepare for row in _item_rows(version)} == {'"SMALL"'}


@pytest.mark.django_db
def test_the_index_of_an_item_is_unique_in_the_version_and_is_the_document_index():
    dataset = _dataset(_name("param-index"))
    version = _import(
        dataset,
        _csv(
            _name("param-index"),
            prefixes=2,
            rows=[
                *_param("lookup", ACTIVE, INACTIVE),
                *_model_with_param("Person", "other", SMALL),
            ],
        ),
    )
    stored = [row.index for row in VersionElement.objects.filter(version=version, current_id__isnull=False)]
    stored = [index for index in stored if index is not None]
    assert len(set(stored)) == len(stored)

    doc = as_lt(render_manifest(version))

    small = _item_row(version, '"SMALL"')
    [path] = [key for key in doc["param"] if key.endswith("/Person/other")]
    assert small.index == doc["param"][path]["index"]
    assert all(row.index is None for row in _param_rows(version))


@pytest.mark.django_db
def test_the_items_of_a_param_are_one_head_and_its_continuations_in_order():
    dataset = _dataset(_name("param-order"))
    version = _import(dataset, _csv(_name("param-order"), rows=[*_param("lookup", ACTIVE, INACTIVE)]))

    doc = as_lt(render_manifest(version))

    [head] = [key for key in doc["param"] if key.endswith("/lookup")]
    assert doc["param"][head]["given"]["prepare"] == "'ACTIVE'"
    [append] = [key for key in doc["append"] if key.startswith(head)]
    assert doc["append"][append]["given"]["prepare"] == "'INACTIVE'"
    assert doc["append"][append]["parent"] == {"type": "param", "path": head}


@pytest.mark.django_db
def test_backfill_gives_the_param_and_item_rows_their_content_and_a_unique_index():
    dataset = _dataset(_name("param-backfill"))
    version = _import(
        dataset,
        _csv(
            _name("param-backfill"),
            prefixes=2,
            rows=[
                *_param("lookup", ACTIVE, INACTIVE),
                *_model_with_param("Person", "other", SMALL),
                *_resource_with_param("case", "result", {"prepare": "body()"}),
            ],
        ),
    )

    def content(row: VersionElement) -> tuple:
        element = row.current
        if row.element_type_id == _param_type().pk:
            return (element.name, element.owner_uuid)
        return (
            element.name,
            element.uri,
            element.param_uuid,
            element.ref,
            element.source,
            element.prepare,
            element.level_given,
            element.count,
            element.status,
            element.access,
            element.visibility,
            element.eli,
            _translations(element),
        )

    rows = [*_param_rows(version), *_item_rows(version)]
    imported = {row.uuid: content(row) for row in rows}
    _forget_params()

    backfill.backfill_params(django_apps, None)

    rows = [*_param_rows(version), *_item_rows(version)]
    assert {row.uuid: content(row) for row in rows} == imported
    assert all((row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk) for row in rows)
    assert all(row.index is None for row in _param_rows(version))
    own = list(VersionElement.objects.filter(version=version, current_id__isnull=False).exclude(index=None))
    assert len({row.index for row in own}) == len(own)
    other = [row.index for row in own if row.element_type_id not in (_item_type().pk, _param_type().pk)]
    assert min(row.index for row in _item_rows(version)) > max(other)


@pytest.mark.django_db
def test_backfill_shares_one_variation_between_versions_with_the_same_content():
    dataset = _dataset(_name("param-shared"))
    version = _import(dataset, _csv(_name("param-shared"), rows=[*_param("lookup", ACTIVE)]))
    second = VersionFactory(
        dataset=dataset,
        parent=version,
        draft=True,
        status=VersionStatus.DRAFT,
        major=version.major,
        minor=version.minor,
        patch=version.patch,
    )
    _copy_legacy_params(version, second)
    _forget_params()

    backfill.backfill_params(django_apps, None)

    assert _item_row(version, '"ACTIVE"').current_id == _item_row(second, '"ACTIVE"').current_id
    assert ParamItemElement.objects.filter(uuid=_item_row(version, '"ACTIVE"').uuid).count() == 1
    assert ParamElement.objects.count() == 1


@pytest.mark.django_db
def test_backfill_gives_no_row_to_a_param_whose_owner_has_no_row_in_the_version():
    dataset = _dataset(_name("param-orphan"))
    version = _import(dataset, _csv(_name("param-orphan"), rows=_model_with_param("Person", "other", SMALL)))
    VersionElement.objects.filter(version=version, uuid=_model_uuid(version)).delete()
    _forget_params()

    backfill.backfill_params(django_apps, None)

    assert not _param_rows(version).exists()
    assert not _item_rows(version).exists()


@pytest.mark.django_db
def test_a_param_of_a_released_version_stays_in_its_released_version_after_a_draft_changes_it():
    dataset = _dataset(_name("param-released"))
    version = _import(dataset, _csv(_name("param-released"), rows=[*_param("lookup", ACTIVE)]))
    _released(version)
    draft = create_draft(dataset, version)
    edit_element(draft, _item_row(version, '"ACTIVE"').uuid, {"title": {"lt": "Naujas"}})

    released = _item_rows(version).get()
    assert _translations(released.current) == {"title": {"lt": "Aktyvus"}, "description": {"lt": "Galioja"}}


def test_the_legacy_param_owner_link_is_nullable_for_rows_the_new_code_writes():
    field = Param._meta.get_field("content_type")
    object_field = Param._meta.get_field("object_id")
    assert field.null and field.blank
    assert object_field.null and object_field.blank
    assert ParamItem._meta.get_field("param").null
    assert ParamElement._meta.get_field("owner_uuid").blank
