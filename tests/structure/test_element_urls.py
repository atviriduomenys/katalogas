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
from vitrina.structure.models import Enum, EnumItem, EnumItemElement, Metadata, Version, VersionElement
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
