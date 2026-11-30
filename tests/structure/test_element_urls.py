"""The element routes take the element keys, not legacy pks (spec 6.9, "Element URL keys"; task 35-1-02f).

The version here has its element rows only: no `Metadata`, `Enum` or `EnumItem` row, so a route that still looks up the
legacy rows fails.
"""

import re

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from django_webtest import DjangoTestApp

from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_enum_element import ACTIVE, INACTIVE, _enum, _property
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.structure import VersionStatus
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
from vitrina.structure.services import create_draft, enum_uuid
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db

ELEMENT_KEYS = ("enum-create", "enum-update", "enum-delete", "enum-named-update", "enum-named-delete")


def _version(slug: str) -> Version:
    """A draft with the model `Person`, its string property `size` and the inline enum of `size`, as element rows."""
    rows = [*_model("Person", title="A"), _property("size"), *_enum("", ACTIVE, INACTIVE)]
    return _import(_dataset(_name(slug)), _csv(_name(slug), rows=rows))


def _element_rows_only(version: Version) -> None:
    """Removes the legacy rows of the version: its `Metadata`, `Enum` and `EnumItem` rows."""
    Enum.objects.filter(metadata_version=version).delete()
    EnumItem.objects.filter(metadata_version=version).delete()
    Metadata.objects.filter(metadata_version=version).delete()


def _item_uuid(version: Version, prepare: str) -> str:
    """The uuid of the item row whose value is `prepare`, as the page and the routes key it."""
    element = EnumItemElement.objects.get(
        pk__in=VersionElement.objects.filter(version=version, element_type=_item_type()).values("current_id"),
        prepare=prepare,
    )
    return VersionElement.objects.get(version=version, element_type=_item_type(), current_id=element.pk).uuid


def _item_type() -> ContentType:
    return ContentType.objects.get_for_model(EnumItemElement)


def _named_version(slug: str, *lists: str) -> Version:
    """A draft with the named enum lists `lists` (two items each) and the model `Person`, as element rows only."""
    rows = [*(row for name in lists for row in _enum(name, ACTIVE, INACTIVE)), *_model("Person", title="A")]
    version = _import(_dataset(_name(slug)), _csv(_name(slug), rows=rows))
    _element_rows_only(version)
    return version


def _header_uuid(version: Version) -> str:
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    ).uuid


def _list_row(version: Version, list_uuid: str) -> VersionElement:
    return VersionElement.objects.get(version=version, uuid=list_uuid, element_type=_list_type())


def _current_name(version: Version) -> str:
    return next(
        row.current.name
        for row in VersionElement.objects.filter(version=version, element_type=_list_type(), current_id__isnull=False)
    )


def _is_current_list(version: Version, list_uuid: str) -> bool:
    """True when the list is a current element of the version. A list the draft added and deleted has no row at all."""
    row = VersionElement.objects.filter(version=version, uuid=list_uuid, element_type=_list_type()).first()
    return row is not None and row.current_id is not None


def _list_type() -> ContentType:
    return ContentType.objects.get_for_model(EnumElement)


def _items_of(version: Version, list_uuid: str) -> list[VersionElement]:
    """The current item rows whose parent link is `list_uuid`."""
    return [
        row
        for row in VersionElement.objects.filter(version=version, element_type=_item_type(), current_id__isnull=False)
        if row.current.enum_uuid == list_uuid
    ]


def _all_patterns(patterns, prefix: str = ""):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _all_patterns(pattern.url_patterns, prefix + str(pattern.pattern))
        elif isinstance(pattern, URLPattern):
            yield pattern.name, prefix + str(pattern.pattern)


class TestEnumRoutes:
    def test_enum_create_is_under_the_property_of_the_model(self):
        version = _version("url-enum-add")

        url = reverse("enum-create", args=[version.dataset_id, version.pk, "Person", "size"])

        assert url == f"/datasets/{version.dataset_id}/versions/{version.pk}/models/Person/size/enum/add/"

    def test_enum_create_page_opens_from_the_element_rows(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-enum-add-page")
        _element_rows_only(version)

        url = reverse("enum-create", args=[version.dataset_id, version.pk, "Person", "size"])
        form = app.get(url).forms["enum-form"]

        assert form is not None

    def test_enum_add_writes_the_item_row_and_the_page_shows_it(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-enum-add-item")
        form = app.get(reverse("enum-create", args=[version.dataset_id, version.pk, "Person", "size"])).forms[
            "enum-form"
        ]
        form["value"] = '"TESTER"'
        form["title"] = "Tester item"
        form.submit()

        item_uuid = _item_uuid(version, '"TESTER"')
        legacy = Metadata.objects.get(
            metadata_version=version, content_type=ContentType.objects.get_for_model(EnumItem), uuid=item_uuid
        )
        html = app.get(reverse("property-structure", args=[version.dataset_id, version.pk, "Person", "size"])).text
        change = reverse("enum-update", args=[version.dataset_id, version.pk, "Person", "size", item_uuid])
        delete = reverse("enum-delete", args=[version.dataset_id, version.pk, "Person", "size", item_uuid])
        change_form = app.get(change).forms["enum-form"]

        assert legacy.prepare == '"TESTER"'
        assert change in html and delete in html
        assert change_form["value"].value == '"TESTER"'
        assert app.get(delete).status_code == 200

    def test_enum_add_creates_the_list_when_the_property_has_none(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _import(
            _dataset(_name("url-enum-add-list")),
            _csv(_name("url-enum-add-list"), rows=[*_model("Person", title="A"), _property("color")]),
        )
        prop_uuid = VersionElement.objects.get(
            version=version,
            element_type=ContentType.objects.get_for_model(PropertyElement),
            name="color",
            current_id__isnull=False,
        ).uuid
        form = app.get(reverse("enum-create", args=[version.dataset_id, version.pk, "Person", "color"])).forms[
            "enum-form"
        ]
        form["value"] = '"RED"'
        form.submit()

        list_uuid = enum_uuid(prop_uuid, "")
        assert _list_row(version, list_uuid).current.name == ""
        assert [row.current.prepare for row in _items_of(version, list_uuid)] == ['"RED"']

    def test_enum_item_change_is_keyed_by_the_item_uuid(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-enum-change")
        _element_rows_only(version)
        item_uuid = _item_uuid(version, '"ACTIVE"')

        url = reverse("enum-update", args=[version.dataset_id, version.pk, "Person", "size", item_uuid])
        form = app.get(url).forms["enum-form"]

        assert url == f"/datasets/{version.dataset_id}/versions/{version.pk}/models/Person/size/{item_uuid}/change/"
        assert form["value"].value == '"ACTIVE"'
        assert form["title"].value == "Aktyvus"

    def test_enum_item_delete_is_keyed_by_the_item_uuid(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-enum-delete")
        _element_rows_only(version)
        item_uuid = _item_uuid(version, '"ACTIVE"')

        url = reverse("enum-delete", args=[version.dataset_id, version.pk, "Person", "size", item_uuid])
        response = app.get(url)

        assert url.endswith(f"/size/{item_uuid}/delete/")
        assert response.status_code == 200
        assert response.forms["delete-form"] is not None

    def test_property_page_links_the_item_buttons_by_the_item_uuid(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-enum-links")
        item_uuids = [_item_uuid(version, '"ACTIVE"'), _item_uuid(version, '"INACTIVE"')]
        page = reverse("property-structure", args=[version.dataset_id, version.pk, "Person", "size"])

        html = app.get(page).text

        for item_uuid in item_uuids:
            assert reverse("enum-update", args=[version.dataset_id, version.pk, "Person", "size", item_uuid]) in html
            assert reverse("enum-delete", args=[version.dataset_id, version.pk, "Person", "size", item_uuid]) in html
        assert not re.search(r"/enum/\d+/", html)
        assert reverse("enum-create", args=[version.dataset_id, version.pk, "Person", "size"]) in html

    def test_no_enum_route_has_an_int_converter_for_an_element_key(self):
        routes = dict(_all_patterns(get_resolver().url_patterns))

        for name in ELEMENT_KEYS:
            if name not in routes:
                continue
            converters = set(re.findall(r"<int:(\w+)>", routes[name]))
            assert converters <= {"pk", "version_id"}, (name, routes[name])


class TestNamedEnumRoutes:
    """The named enum routes rename and delete a dataset's list by its name, on element rows (spec 6.9, D-011)."""

    def test_named_enum_change_renames_the_list_and_moves_its_items(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _named_version("url-named-rename", "Status")
        header, old_uuid = _header_uuid(version), enum_uuid(_header_uuid(version), "Status")
        new_uuid = enum_uuid(header, "State")

        form = app.get(reverse("enum-named-update", args=[version.dataset_id, version.pk, "Status"])).forms[
            "enum-name-form"
        ]
        form["name"] = "State"
        resp = form.submit()

        assert resp.location == reverse("dataset-structure", args=[version.dataset_id, version.pk])
        assert not _is_current_list(version, old_uuid)
        assert _list_row(version, new_uuid).current.name == "State"
        assert len(_items_of(version, new_uuid)) == 2
        assert _items_of(version, old_uuid) == []
        assert not Enum.objects.filter(metadata_version=version).exists()
        assert not Metadata.objects.filter(metadata_version=version).exists()

    def test_named_enum_change_to_the_same_name_changes_nothing(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _named_version("url-named-same", "Status")
        list_uuid = enum_uuid(_header_uuid(version), "Status")

        form = app.get(reverse("enum-named-update", args=[version.dataset_id, version.pk, "Status"])).forms[
            "enum-name-form"
        ]
        resp = form.submit()

        assert resp.location == reverse("dataset-structure", args=[version.dataset_id, version.pk])
        assert _list_row(version, list_uuid).current.name == "Status"
        assert len(_items_of(version, list_uuid)) == 2

    def test_named_enum_change_refuses_a_name_another_list_has(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _named_version("url-named-taken", "Status", "Size")
        list_uuid = enum_uuid(_header_uuid(version), "Status")

        form = app.get(reverse("enum-named-update", args=[version.dataset_id, version.pk, "Status"])).forms[
            "enum-name-form"
        ]
        form["name"] = "Size"
        resp = form.submit()

        assert "name" in resp.context["form"].errors
        assert _list_row(version, list_uuid).current.name == "Status"
        assert len(_items_of(version, list_uuid)) == 2

    def test_named_enum_delete_removes_the_list_and_its_items(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _named_version("url-named-delete", "Status")
        list_uuid = enum_uuid(_header_uuid(version), "Status")
        url = reverse("enum-named-delete", args=[version.dataset_id, version.pk, "Status"])

        assert app.get(url).status_code == 200
        resp = app.post(url)

        assert resp.location == reverse("dataset-structure", args=[version.dataset_id, version.pk])
        assert not _is_current_list(version, list_uuid)
        assert _items_of(version, list_uuid) == []

    def test_named_enum_routes_404_for_a_name_the_version_has_not(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _named_version("url-named-missing", "Status")

        url = reverse("enum-named-update", args=[version.dataset_id, version.pk, "Nope"])
        assert app.get(url, expect_errors=True).status_code == 404
        url = reverse("enum-named-delete", args=[version.dataset_id, version.pk, "Nope"])
        assert app.get(url, expect_errors=True).status_code == 404

    def test_named_enum_routes_refuse_a_released_version(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _named_version("url-named-released", "Status")
        list_uuid = enum_uuid(_header_uuid(version), "Status")
        Version.objects.filter(pk=version.pk).update(draft=False, status=VersionStatus.PRE_RELEASE)

        resp = app.post(reverse("enum-named-delete", args=[version.dataset_id, version.pk, "Status"]))

        assert resp.location == reverse("dataset-structure", args=[version.dataset_id, version.pk])
        assert _list_row(version, list_uuid).current.name == "Status"

    def test_named_enum_renamed_back_in_the_same_draft_is_restored(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        released = _named_version("url-named-back", "Status")
        Version.objects.filter(pk=released.pk).update(
            draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0
        )
        draft = create_draft(released.dataset)
        list_uuid = enum_uuid(_header_uuid(draft), "Status")

        for name in ("State", "Status"):
            form = app.get(reverse("enum-named-update", args=[draft.dataset_id, draft.pk, _current_name(draft)])).forms[
                "enum-name-form"
            ]
            form["name"] = name
            form.submit()

        assert _list_row(draft, list_uuid).current.name == "Status"
        assert len(_items_of(draft, list_uuid)) == 2
        assert not _is_current_list(draft, enum_uuid(_header_uuid(draft), "State"))
