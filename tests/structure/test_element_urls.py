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
from tests.structure.test_element_rows import add_element, add_model, add_property
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.test_param_element import _resource_with_param
from vitrina.datasets.factories import DatasetFactory
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.models import DatasetDistribution
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import (
    DatasetHeader,
    DistributionElement,
    Enum,
    EnumElement,
    EnumItem,
    EnumItemElement,
    Metadata,
    Model,
    ModelElement,
    ModelScope,
    Param,
    ParamElement,
    ParamItem,
    ParamItemElement,
    ModelScopeElement,
    Property,
    PropertyElement,
    Version,
    VersionElement,
)
from vitrina.structure.element_rows import model_row_named
from vitrina.structure import element_reads
from vitrina.structure.services import create_draft, enum_uuid, param_line_values, param_uuid, write_param
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db

ELEMENT_KEYS = (
    "enum-create",
    "enum-update",
    "enum-delete",
    "enum-named-update",
    "enum-named-delete",
    "model-scope-detail",
    "model-scope-update",
    "model-scope-delete",
)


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
        legacy = EnumItem.objects.get(metadata_version=version, element_uuid=item_uuid)
        html = app.get(reverse("property-structure", args=[version.dataset_id, version.pk, "Person", "size"])).text
        change = reverse("enum-update", args=[version.dataset_id, version.pk, "Person", "size", item_uuid])
        delete = reverse("enum-delete", args=[version.dataset_id, version.pk, "Person", "size", item_uuid])
        change_form = app.get(change).forms["enum-form"]

        assert str(legacy) == '"TESTER"'
        assert not Metadata.objects.filter(metadata_version=version, uuid=item_uuid).exists()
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


def _scope_version(slug: str) -> Version:
    """A draft with the models `Person` and `Place`, each with its property `id`, as element rows only (no legacy rows)."""
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-person", "Person", title="Asmuo")
    add_property(version, "p-person", "m-person", "id", access="public")
    add_model(version, "m-place", "Place", title="Vieta")
    add_property(version, "p-place", "m-place", "id", access="public")
    return version


def _add_scope(version: Version, model_uuid: str, name: str, *, uuid_: str, title: str = "") -> ModelScopeElement:
    element = ModelScopeElement.objects.create(
        uuid=uuid_, name=name, ref=name, model_uuid=model_uuid, prepare="select(id)", title=title
    )
    add_element(version, element, uuid_, parent_uuid=model_uuid)
    return element


def _scope_url(version: Version, model: str, name: str, action: str = "") -> str:
    base = reverse("model-scope-detail", args=[version.dataset_id, version.pk, model, name])
    return base + action


def _scope_row_html(page, url: str):
    """The table row of the scope list whose link is `url` (the side menu has a link to it too, outside a table)."""
    return next(link.find_parent("tr") for link in page.html.find_all("a", href=url) if link.find_parent("tr"))


class TestScopeRoutes:
    """The scope routes take the scope name, and the scope lists read the scope rows of the version (spec 6.9, D-003)."""

    def test_scope_routes_are_keyed_by_the_scope_name(self):
        version = _scope_version("url-scope-keys")

        base = f"/datasets/{version.dataset_id}/versions/{version.pk}/models/Person/scope/ids/"
        assert _scope_url(version, "Person", "ids") == base
        assert _scope_url(version, "Person", "ids", "change/") == base + "change/"
        assert _scope_url(version, "Person", "ids", "delete/") == base + "delete/"

    def test_scope_detail_resolves_the_scope_by_name_with_no_legacy_row(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _scope_version("url-scope-detail")
        _add_scope(version, "m-person", "ids", uuid_="s-person-ids", title="Identifikatoriai")

        resp = app.get(_scope_url(version, "Person", "ids"))

        assert resp.status_code == 200
        assert resp.context["scope"].uuid == "s-person-ids"
        assert not ModelScope.objects.filter(metadata_version=version).exists()
        legacy_types = [ContentType.objects.get_for_model(model) for model in (Model, Property, ModelScope)]
        assert not Metadata.objects.filter(metadata_version=version, content_type__in=legacy_types).exists()

    def test_scope_change_page_opens_on_the_scope_row(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _scope_version("url-scope-change")
        _add_scope(version, "m-person", "ids", uuid_="s-person-ids", title="Identifikatoriai")

        form = app.get(_scope_url(version, "Person", "ids", "change/")).forms["property-form"]

        assert form["ref"].value == "ids"
        assert form["prepare"].value == "select(id)"

    def test_scope_delete_page_opens_on_the_scope_row(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _scope_version("url-scope-delete")
        _add_scope(version, "m-person", "ids", uuid_="s-person-ids")

        assert app.get(_scope_url(version, "Person", "ids", "delete/")).status_code == 200

    def test_two_models_with_a_scope_of_one_name_resolve_to_the_model_in_the_url(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _scope_version("url-scope-two")
        _add_scope(version, "m-person", "ids", uuid_="s-person-ids", title="Asmens")
        _add_scope(version, "m-place", "ids", uuid_="s-place-ids", title="Vietos")

        for model, uuid_ in (("Person", "s-person-ids"), ("Place", "s-place-ids")):
            resp = app.get(_scope_url(version, model, "ids"))
            assert resp.context["scope"].uuid == uuid_
            assert resp.context["model"].name == model

    def test_model_page_lists_the_scopes_of_the_version_with_links_by_name(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _scope_version("url-scope-list")
        _add_scope(version, "m-person", "ids", uuid_="s-ids")
        _add_scope(version, "m-person", "codes", uuid_="s-codes")
        _add_scope(version, "m-place", "other", uuid_="s-other")
        page = reverse("model-structure", args=[version.dataset_id, version.pk, "Person"])

        html = app.get(page).text

        for name in ("ids", "codes"):
            assert _scope_url(version, "Person", name) in html
            assert _scope_url(version, "Person", name, "change/") in html
            assert _scope_url(version, "Person", name, "delete/") in html
        assert _scope_url(version, "Person", "other") not in html
        assert not re.search(r"/scope/\d+/", html)

    def test_property_page_side_menu_lists_the_scopes_of_its_model_by_name(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _scope_version("url-scope-side")
        _add_scope(version, "m-person", "ids", uuid_="s-ids")
        _add_scope(version, "m-place", "other", uuid_="s-other")
        page = reverse("property-structure", args=[version.dataset_id, version.pk, "Person", "id"])

        html = app.get(page).text

        assert _scope_url(version, "Person", "ids") in html
        assert _scope_url(version, "Person", "other") not in html
        assert not re.search(r"/scope/\d+/", html)

    def test_scope_list_status_tag_reads_the_state_of_the_version(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        released = VersionFactory(
            dataset=DatasetFactory(),
            draft=False,
            status=VersionStatus.STABLE,
            version=1,
            external_version="1.0.0",
        )
        add_model(released, "m-person", "Person", title="Asmuo")
        add_property(released, "p-person", "m-person", "id", access="public")
        _add_scope(released, "m-person", "ids", uuid_="s-ids")
        page = reverse("model-structure", args=[released.dataset_id, released.pk, "Person"])

        resp = app.get(page)

        tags = [
            tag.get_text(strip=True)
            for tag in _scope_row_html(resp, _scope_url(released, "Person", "ids")).select("span.tag")
        ]
        assert tags == ["1.0.0"]

    def test_scope_list_of_a_draft_shows_the_draft_tag(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _scope_version("url-scope-draft-tag")
        _add_scope(version, "m-person", "ids", uuid_="s-ids")
        page = reverse("model-structure", args=[version.dataset_id, version.pk, "Person"])

        resp = app.get(page)

        tags = [
            tag.get_text(strip=True)
            for tag in _scope_row_html(resp, _scope_url(version, "Person", "ids")).select("span.tag")
        ]
        assert tags == ["(rengiama)"]

    def test_scope_add_writes_the_scope_row_and_the_page_lists_it(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-scope-add")
        form = app.get(reverse("model-scope-create", args=[version.dataset_id, version.pk, "Person"])).forms[
            "property-form"
        ]
        form["ref"] = "ids"
        form["prepare"] = "select(id)"
        form.submit()

        row = VersionElement.objects.get(
            version=version, element_type=ContentType.objects.get_for_model(ModelScopeElement), current_id__isnull=False
        )
        person = VersionElement.objects.get(
            version=version, element_type=ContentType.objects.get_for_model(ModelElement), current_id__isnull=False
        )
        legacy = ModelScope.objects.get(metadata_version=version)
        html = app.get(reverse("model-structure", args=[version.dataset_id, version.pk, "Person"])).text

        assert row.current.name == "ids"
        assert row.current.model_uuid == person.uuid
        assert legacy.element_uuid == row.uuid
        assert not Metadata.objects.filter(
            metadata_version=version, content_type=ContentType.objects.get_for_model(ModelScope)
        ).exists()
        assert _scope_url(version, "Person", "ids") in html


def _create_scope(app: DjangoTestApp, version: Version, ref: str, prepare: str = "select(id)"):
    """Posts the scope create form of `Person` (the legacy and the scope row are written, D-012)."""
    form = app.get(reverse("model-scope-create", args=[version.dataset_id, version.pk, "Person"])).forms[
        "property-form"
    ]
    form["ref"] = ref
    form["prepare"] = prepare
    return form.submit()


def _current_scope_uuid(version: Version, ref: str) -> str | None:
    """The uuid of the current scope row of `version` named `ref`, None when there is none."""
    for row in VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(ModelScopeElement), current_id__isnull=False
    ):
        if row.current.name == ref:
            return row.uuid
    return None


def _model_uuid(version: Version) -> str:
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(ModelElement), current_id__isnull=False
    ).uuid


def _model_page_url(version: Version) -> str:
    return reverse("model-structure", args=[version.dataset_id, version.pk, "Person"])


class TestElementWrites:
    """The change and delete views write the element row beside the legacy row, in the same draft (spec 6.9, D-013)."""

    def test_scope_change_writes_the_scope_row_and_the_list_shows_it(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-scope-change-row")
        _create_scope(app, version, "ids")
        scope_uuid = _current_scope_uuid(version, "ids")
        form = app.get(_scope_url(version, "Person", "ids", "change/")).forms["property-form"]
        form["ref"] = "codes"
        form["prepare"] = "select(code)"
        form["title"] = "Kodai"

        resp = form.submit()

        row = VersionElement.objects.get(version=version, uuid=scope_uuid, current_id__isnull=False).current
        html = app.get(_model_page_url(version)).text
        assert resp.location == _model_page_url(version)
        assert (row.name, row.ref, row.prepare, row.title) == ("codes", "codes", "select(code)", "Kodai")
        assert not Metadata.objects.filter(
            metadata_version=version, content_type=ContentType.objects.get_for_model(ModelScope)
        ).exists()
        assert _current_scope_uuid(version, "ids") is None
        assert _scope_url(version, "Person", "codes") in html
        assert _scope_url(version, "Person", "ids") not in html
        assert app.get(_scope_url(version, "Person", "ids"), expect_errors=True).status_code == 404
        assert app.get(_scope_url(version, "Person", "codes")).status_code == 200

    def test_scope_change_to_a_name_another_scope_of_the_model_has_is_refused(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-scope-change-taken")
        _create_scope(app, version, "ids")
        _create_scope(app, version, "codes")
        scope_uuid = _current_scope_uuid(version, "codes")
        form = app.get(_scope_url(version, "Person", "codes", "change/")).forms["property-form"]
        form["ref"] = "ids"

        resp = form.submit()

        assert "ref" in resp.context["form"].errors
        assert VersionElement.objects.get(version=version, uuid=scope_uuid).current.name == "codes"

    def test_scope_create_refuses_a_name_the_model_has(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-scope-create-taken")
        _create_scope(app, version, "ids")

        resp = _create_scope(app, version, "ids")

        assert "ref" in resp.context["form"].errors
        assert ModelScopeElement.objects.filter(model_uuid=_model_uuid(version)).count() == 1

    def test_scope_delete_removes_the_scope_row_and_the_list_drops_it(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-scope-delete-row")
        _create_scope(app, version, "ids")
        scope_uuid = _current_scope_uuid(version, "ids")

        resp = app.post(_scope_url(version, "Person", "ids", "delete/"))

        assert resp.status_code == 302
        assert not VersionElement.objects.filter(version=version, uuid=scope_uuid, current_id__isnull=False).exists()
        assert not ModelScope.objects.filter(metadata_version=version).exists()
        assert _scope_url(version, "Person", "ids") not in app.get(_model_page_url(version)).text

    def test_enum_item_change_writes_the_item_row_and_the_page_shows_it(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-enum-item-row")
        item_uuid = _item_uuid(version, '"ACTIVE"')
        form = app.get(
            reverse("enum-update", args=[version.dataset_id, version.pk, "Person", "size", item_uuid])
        ).forms["enum-form"]
        form["title"] = "Įjungta"
        form["access"] = str(Metadata.PUBLIC)

        form.submit()

        row = VersionElement.objects.get(version=version, uuid=item_uuid, current_id__isnull=False).current
        legacy = EnumItem.objects.get(metadata_version=version, element_uuid=item_uuid)
        page = app.get(reverse("property-structure", args=[version.dataset_id, version.pk, "Person", "size"])).text
        assert (row.prepare, row.title, row.access) == ('"ACTIVE"', "Įjungta", "public")
        assert str(legacy) == '"ACTIVE"'
        assert not Metadata.objects.filter(metadata_version=version, uuid=item_uuid).exists()
        assert "Įjungta" in page

    def test_enum_item_delete_removes_the_item_row_and_the_page_drops_it(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _version("url-enum-item-delete-row")
        item_uuid = _item_uuid(version, '"INACTIVE"')
        change = reverse("enum-update", args=[version.dataset_id, version.pk, "Person", "size", item_uuid])

        app.post(reverse("enum-delete", args=[version.dataset_id, version.pk, "Person", "size", item_uuid]))

        assert not VersionElement.objects.filter(version=version, uuid=item_uuid, current_id__isnull=False).exists()
        assert not Metadata.objects.filter(metadata_version=version, uuid=item_uuid).exists()
        page = app.get(reverse("property-structure", args=[version.dataset_id, version.pk, "Person", "size"])).text
        assert change not in page


def _chain(slug: str, *, child_rows: list[dict] = ()) -> Version:
    """A draft of Grand <- Parent <- Child (each a base of the next). `code` is in Grand and Parent, `other` in Parent.

    `child_rows` are the rows of Child after its model row (its own properties).
    """
    rows = [
        *_model("Grand"),
        _property("code", type="string"),
        {"base": "Grand"},
        *_model("Parent"),
        _property("code", type="integer"),
        _property("other", type="string"),
        {"base": "Parent"},
        *_model("Child"),
        *child_rows,
    ]
    return _import(_dataset(_name(slug)), _csv(_name(slug), rows=rows))


def _model_uuid_of(version: Version, name: str) -> str:
    return model_row_named(version, name).uuid


def _base_url(version: Version, model: str, prop: str, action: str) -> str:
    """The inherit ("create") or uninherit ("delete") URL of the base property `prop` of `model`."""
    route = {"inherit": "base-property-create", "uninherit": "base-property-delete"}[action]
    return reverse(route, args=[version.dataset_id, version.pk, model, prop])


def _model_page(version: Version, model: str) -> str:
    return reverse("model-structure", args=[version.dataset_id, version.pk, model])


def _current_prop_uuid(version: Version, model_uuid: str, name: str) -> str | None:
    """The uuid of the current property row `name` of the model `model_uuid` in `version`, None when there is none."""
    for row in VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(PropertyElement), current_id__isnull=False
    ):
        if row.current.model_uuid == model_uuid and row.current.name == name:
            return row.uuid
    return None


def _prop_legacy_rows(version: Version, uuid_: str) -> list[Property]:
    """The legacy property rows of the element `uuid_` in `version`, by its element key (D-065)."""
    return list(Property.objects.filter(metadata_version=version, element_uuid=uuid_))


class TestBasePropertyRoutes:
    """The base property routes take the model and property names (spec 6.9, D-006, D-008)."""

    def test_base_property_routes_are_keyed_by_the_model_and_property_names(self):
        version = _chain("url-base-keys")

        base = f"/datasets/{version.dataset_id}/versions/{version.pk}/models/Child/code/"
        assert _base_url(version, "Child", "code", "inherit") == base + "inherit/"
        assert _base_url(version, "Child", "code", "uninherit") == base + "uninherit/"

    def test_no_base_route_has_an_int_converter_for_an_element_key(self):
        routes = dict(_all_patterns(get_resolver().url_patterns))

        for name in ("base-property-create", "base-property-delete"):
            converters = set(re.findall(r"<int:(\w+)>", routes[name]))
            assert converters <= {"pk", "version_id"}, (name, routes[name])

    def test_inherit_takes_the_nearest_model_of_the_chain_that_has_the_name(self):
        from vitrina.structure import element_reads

        version = _chain("url-base-nearest")
        found = element_reads.nearest_base_properties(version, _model_uuid_of(version, "Child"))

        base_uuid, prop = found["code"]
        assert base_uuid == _model_uuid_of(version, "Parent")
        assert prop.type == "integer"
        assert found["other"][0] == _model_uuid_of(version, "Parent")
        assert set(found) == {"id", "code", "other"}

    def test_inherit_adds_the_property_with_its_element_row_and_the_legacy_row_of_one_uuid(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-inherit")
        child = _model_uuid_of(version, "Child")

        resp = app.get(_base_url(version, "Child", "code", "inherit"))

        uuid_ = _current_prop_uuid(version, child, "code")
        assert resp.status_code == 302
        assert resp.location == _model_page(version, "Child")
        assert VersionElement.objects.get(version=version, uuid=uuid_).current.type == ""
        [legacy] = _prop_legacy_rows(version, uuid_)
        assert legacy.name == "code"

    def test_inherit_resolves_the_base_property_with_no_legacy_row_of_the_base(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-inherit-no-legacy")
        Metadata.objects.filter(
            metadata_version=version,
            content_type=ContentType.objects.get_for_model(Property),
            name__in=["code", "other"],
        ).delete()

        resp = app.get(_base_url(version, "Child", "code", "inherit"))

        assert resp.status_code == 302
        assert _current_prop_uuid(version, _model_uuid_of(version, "Child"), "code") is not None

    def test_inherit_of_a_name_no_base_has_is_404(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-inherit-none")

        assert app.get(_base_url(version, "Child", "nothing", "inherit"), expect_errors=True).status_code == 404

    def test_inherit_of_a_name_the_model_has_adds_nothing(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-inherit-own", child_rows=[_property("code", type="string")])
        child = _model_uuid_of(version, "Child")
        before = _current_prop_uuid(version, child, "code")

        resp = app.get(_base_url(version, "Child", "code", "inherit"))

        assert resp.status_code == 302
        assert _current_prop_uuid(version, child, "code") == before
        assert len(_prop_legacy_rows(version, before)) == 1

    def test_inherit_on_a_released_version_changes_nothing(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-inherit-released")
        Version.objects.filter(pk=version.pk).update(draft=False, status=VersionStatus.PRE_RELEASE)

        resp = app.get(_base_url(version, "Child", "code", "inherit"))

        assert resp.status_code == 302
        assert _current_prop_uuid(version, _model_uuid_of(version, "Child"), "code") is None

    def test_uninherit_removes_the_own_inherited_property_and_its_legacy_row(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-uninherit", child_rows=[_property("code", type="string")])
        child = _model_uuid_of(version, "Child")
        uuid_ = _current_prop_uuid(version, child, "code")

        resp = app.get(_base_url(version, "Child", "code", "uninherit"))

        assert resp.status_code == 302
        assert resp.location == _model_page(version, "Child")
        assert _current_prop_uuid(version, child, "code") is None
        assert _prop_legacy_rows(version, uuid_) == []

    def test_uninherit_of_a_property_no_base_has_is_404_and_changes_nothing(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-uninherit-own", child_rows=[_property("own", type="string")])
        child = _model_uuid_of(version, "Child")
        uuid_ = _current_prop_uuid(version, child, "own")

        assert app.get(_base_url(version, "Child", "own", "uninherit"), expect_errors=True).status_code == 404
        assert _current_prop_uuid(version, child, "own") == uuid_

    def test_uninherit_without_the_legacy_row_removes_the_element_only(self, app: DjangoTestApp):
        """A draft with no legacy row (a copy, D-044): the element is removed, and no legacy row is touched."""
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-uninherit-no-legacy", child_rows=[_property("code", type="string")])
        child = _model_uuid_of(version, "Child")
        uuid_ = _current_prop_uuid(version, child, "code")
        Metadata.objects.filter(metadata_version=version, uuid=uuid_).delete()

        assert app.get(_base_url(version, "Child", "code", "uninherit")).status_code == 302
        assert _current_prop_uuid(version, child, "code") is None
        assert _prop_legacy_rows(version, uuid_) == []

    def test_model_page_shows_pridėti_once_for_a_name_of_two_models_of_the_chain(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-button-nearest")

        page = app.get(_model_page(version, "Child"))

        url = _base_url(version, "Child", "code", "inherit")
        [link] = page.html.find_all("a", href=url)
        row = link.find_parent("div", class_="mb-2")
        section = row.find_parent("div", class_="mb-5").find("h4").get_text(strip=True)
        assert section == "Parent"
        assert "Pridėti" in row.get_text()
        assert _base_url(version, "Child", "other", "inherit") in page.text

    def test_model_page_has_no_pridėti_for_a_name_the_model_has(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-button-own", child_rows=[_property("code", type="string")])

        html = app.get(_model_page(version, "Child")).text

        assert _base_url(version, "Child", "code", "inherit") not in html
        assert _base_url(version, "Child", "other", "inherit") in html

    def test_model_page_shows_ištrinti_on_the_own_inherited_properties_only(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-button-delete", child_rows=[_property("code", type="string"), _property("own")])

        html = app.get(_model_page(version, "Child")).text

        assert html.count(f'href="{_base_url(version, "Child", "code", "uninherit")}"') == 1
        assert _base_url(version, "Child", "own", "uninherit") not in html
        assert _base_url(version, "Child", "other", "uninherit") not in html

    def test_model_page_has_no_base_button_for_a_released_version(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _chain("url-base-button-released")
        Version.objects.filter(pk=version.pk).update(draft=False, status=VersionStatus.PRE_RELEASE)

        html = app.get(_model_page(version, "Child")).text

        assert _base_url(version, "Child", "other", "inherit") not in html


def _param_version(slug: str, *lines: dict) -> Version:
    """A draft with the resource `case` and its param `result`, with `lines` (as element rows, with its legacy rows)."""
    return _import(_dataset(_name(slug)), _csv(_name(slug), rows=_resource_with_param("case", "result", *lines)))


def _param_legacy_rows_removed(version: Version) -> None:
    """Removes the legacy param rows of the version: `Param`, `ParamItem` and their `Metadata`. The resource row stays."""
    Metadata.objects.filter(
        metadata_version=version, content_type=ContentType.objects.get_for_model(ParamItem)
    ).delete()
    ParamItem.objects.filter(metadata_version=version).delete()
    Param.objects.filter(metadata_version=version).delete()


def _distribution_uuid(version: Version) -> str:
    return VersionElement.objects.get(
        version=version,
        element_type=ContentType.objects.get_for_model(DistributionElement),
        current_id__isnull=False,
    ).uuid


def _param_element(version: Version, name: str) -> ParamElement | None:
    return element_reads.param_element(version, _distribution_uuid(version), name)


def _param_uuid(version: Version, name: str) -> str:
    return param_uuid(_distribution_uuid(version), name)


def _line_rows(version: Version, param: str) -> list[VersionElement]:
    """The current item rows of the param `param` (a uuid), in index order, as the manifest reads them."""
    rows = VersionElement.objects.filter(
        version=version,
        element_type=ContentType.objects.get_for_model(ParamItemElement),
        current_id__isnull=False,
    ).order_by("index", "pk")
    return [row for row in rows if row.current.param_uuid == param]


def _line_prepares(version: Version, name: str) -> list[str]:
    return [row.current.prepare for row in _line_rows(version, _param_uuid(version, name))]


def _line_titles(version: Version, name: str) -> list[str]:
    return [
        row.current.safe_translation_getter("title", any_language=True) or ""
        for row in _line_rows(version, _param_uuid(version, name))
    ]


class TestParamRoutes:
    """The param routes are keyed by the distribution name and the param name (spec 6.9, "Element URL keys")."""

    def test_param_routes_are_keyed_by_the_distribution_and_the_param_names(self):
        version = _param_version("url-param-keys", {"prepare": '"ONE"'})
        base = f"/datasets/{version.dataset_id}/versions/{version.pk}/resource/case/params/"

        assert reverse("param-create", args=[version.dataset_id, version.pk, "case"]) == base + "add/"
        assert (
            reverse("param-update", args=[version.dataset_id, version.pk, "case", "result"]) == base + "result/change/"
        )
        assert (
            reverse("param-delete", args=[version.dataset_id, version.pk, "case", "result"]) == base + "result/delete/"
        )

    def test_no_dataset_or_model_param_route_is_left(self):
        patterns = [pattern for _name_, pattern in _all_patterns(get_resolver().url_patterns)]

        assert not [pattern for pattern in patterns if "params/<int:" in pattern]
        assert not [pattern for pattern in patterns if pattern.startswith("datasets/<int:pk>/params/")]

    def test_no_route_of_the_element_key_table_has_an_int_converter_for_an_element_key(self):
        routes = dict(_all_patterns(get_resolver().url_patterns))
        table = (
            "enum-update",
            "enum-delete",
            "enum-named-update",
            "enum-named-delete",
            "model-scope-detail",
            "model-scope-update",
            "model-scope-delete",
            "base-property-create",
            "base-property-delete",
            "param-create",
            "param-update",
            "param-delete",
        )

        for name in table:
            converters = set(re.findall(r"<int:(\w+)>", routes[name]))
            assert converters <= {"pk", "version_id"}, (name, routes[name])

    def test_change_resolves_the_param_element_with_no_legacy_row(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-element-only", {"prepare": '"ONE"'}, {"prepare": '"TWO"'})
        _param_legacy_rows_removed(version)

        url = reverse("param-update", args=[version.dataset_id, version.pk, "case", "result"])
        form = app.get(url).forms["param-form"]

        assert form["name"].value == "result"
        assert form["prepare"].value == '"ONE"\n"TWO"'
        assert Param.objects.filter(metadata_version=version).count() == 0
        assert (
            Metadata.objects.filter(
                metadata_version=version, content_type=ContentType.objects.get_for_model(ParamItem)
            ).count()
            == 0
        )

    def test_change_of_a_param_the_distribution_does_not_have_is_404(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-unknown", {"prepare": '"ONE"'})

        url = reverse("param-update", args=[version.dataset_id, version.pk, "case", "other"])

        assert app.get(url, expect_errors=True).status_code == 404

    def test_redirect_of_a_released_param_finds_the_resource_by_its_element_uuid_with_no_metadata_row(
        self, app: DjangoTestApp
    ):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-redirect", {"prepare": '"ONE"'})
        distribution = DatasetDistribution.objects.get(dataset_id=version.dataset_id, metadata_version=version)
        assert distribution.element_uuid == _distribution_uuid(version)
        Metadata.objects.filter(
            content_type=ContentType.objects.get_for_model(DatasetDistribution), object_id=distribution.pk
        ).delete()
        Version.objects.filter(pk=version.pk).update(draft=False, status=VersionStatus.PRE_RELEASE)

        url = reverse("param-update", args=[version.dataset_id, version.pk, "case", "result"])

        assert app.get(url).location.endswith(
            reverse("resource-detail", args=[version.dataset_id, version.pk, distribution.pk])
        )


class TestParamLines:
    """The param form saves each non-empty line as one `ParamItemElement`, in order (spec 6.9; task 35-1-02f, transitional)."""

    def test_a_param_with_three_lines_saves_in_order_and_the_form_shows_them_back(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-lines", {"prepare": '"ONE"'})
        url = reverse("param-update", args=[version.dataset_id, version.pk, "case", "result"])
        form = app.get(url).forms["param-form"]
        form["prepare"] = '"ONE"\n\n"TWO"\n"THREE"\n'

        resp = form.submit()

        assert resp.status_code == 302
        assert _line_prepares(version, "result") == ['"ONE"', '"TWO"', '"THREE"']
        assert app.get(url).forms["param-form"]["prepare"].value == '"ONE"\n"TWO"\n"THREE"'

    def test_saving_keeps_the_uuid_of_each_line_that_stays(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-uuids", {"prepare": '"ONE"'}, {"prepare": '"TWO"'})
        before = [row.uuid for row in _line_rows(version, _param_uuid(version, "result"))]
        form = app.get(reverse("param-update", args=[version.dataset_id, version.pk, "case", "result"])).forms[
            "param-form"
        ]
        form["prepare"] = '"ONE"\n"TWO"\n"THREE"'

        form.submit()

        after = [row.uuid for row in _line_rows(version, _param_uuid(version, "result"))]
        assert after[:2] == before
        assert len(after) == 3

    def test_the_form_title_is_the_first_line_title_and_a_save_leaves_later_lines_their_own(self, app: DjangoTestApp):
        """Guard for D-015: the form's title goes to the first line only (passes on the current code)."""
        app.set_user(UserFactory(is_staff=True))
        version = _param_version(
            "url-param-titles",
            {"prepare": '"A"', "title": "a"},
            {"prepare": '"B"', "title": "b"},
            {"prepare": '"C"', "title": "c"},
        )
        url = reverse("param-update", args=[version.dataset_id, version.pk, "case", "result"])
        form = app.get(url).forms["param-form"]
        assert form["title"].value == "a"
        form["title"] = "z"
        form.submit()

        assert _line_titles(version, "result") == ["z", "b", "c"]

        form = app.get(url).forms["param-form"]
        form["prepare"] = '"A"\n"B"\n"C"\n"D"'
        form.submit()

        assert _line_titles(version, "result") == ["z", "b", "c", ""]

    def test_removed_lines_are_deleted_with_their_rows(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-remove", {"prepare": '"ONE"'}, {"prepare": '"TWO"'}, {"prepare": '"THREE"'})
        two, three = (row.uuid for row in _line_rows(version, _param_uuid(version, "result"))[1:])
        form = app.get(reverse("param-update", args=[version.dataset_id, version.pk, "case", "result"])).forms[
            "param-form"
        ]
        form["prepare"] = '"ONE"'

        form.submit()

        assert _line_prepares(version, "result") == ['"ONE"']
        assert not VersionElement.objects.filter(
            version=version, uuid__in=[two, three], current_id__isnull=False
        ).exists()

    def test_a_line_that_does_not_parse_is_a_form_error_and_changes_nothing(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-bad", {"prepare": '"ONE"'})
        form = app.get(reverse("param-update", args=[version.dataset_id, version.pk, "case", "result"])).forms[
            "param-form"
        ]
        form["prepare"] = '"ONE"\n"TWO" +'

        resp = form.submit()

        assert "prepare" in resp.context["form"].errors
        assert _line_prepares(version, "result") == ['"ONE"']

    def test_a_save_writes_no_legacy_row(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-no-legacy", {"prepare": '"ONE"'})
        _param_legacy_rows_removed(version)
        form = app.get(reverse("param-update", args=[version.dataset_id, version.pk, "case", "result"])).forms[
            "param-form"
        ]
        form["prepare"] = '"ONE"\n"TWO"'

        form.submit()

        assert _line_prepares(version, "result") == ['"ONE"', '"TWO"']
        assert Param.objects.filter(metadata_version=version).count() == 0
        assert not Metadata.objects.filter(
            metadata_version=version, content_type=ContentType.objects.get_for_model(ParamItem)
        ).exists()


class TestParamCreateDeleteRename:
    def test_create_writes_the_param_element_owned_by_the_distribution_and_one_row_per_line(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-create", {"prepare": '"ONE"'})
        url = reverse("param-create", args=[version.dataset_id, version.pk, "case"])
        form = app.get(url).forms["param-form"]
        form["name"] = "other"
        form["prepare"] = '"A"\n"B"'
        form["title"] = "Other"

        resp = form.submit()

        assert resp.status_code == 302
        element = _param_element(version, "other")
        assert element is not None
        assert element.owner_uuid == _distribution_uuid(version)
        assert _line_prepares(version, "other") == ['"A"', '"B"']
        assert {row.current.name for row in _line_rows(version, _param_uuid(version, "other"))} == {"other"}

    def test_create_of_a_name_the_distribution_has_is_a_form_error(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-create-dup", {"prepare": '"ONE"'})
        form = app.get(reverse("param-create", args=[version.dataset_id, version.pk, "case"])).forms["param-form"]
        form["name"] = "result"
        form["prepare"] = '"X"'

        resp = form.submit()

        assert "name" in resp.context["form"].errors
        assert _line_prepares(version, "result") == ['"ONE"']

    def test_rename_moves_the_param_and_its_lines_to_the_new_name(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-rename", {"prepare": '"ONE"'}, {"prepare": '"TWO"'})
        lines = [row.uuid for row in _line_rows(version, _param_uuid(version, "result"))]
        form = app.get(reverse("param-update", args=[version.dataset_id, version.pk, "case", "result"])).forms[
            "param-form"
        ]
        form["name"] = "renamed"

        form.submit()

        assert _param_element(version, "result") is None
        assert _param_element(version, "renamed") is not None
        assert [row.uuid for row in _line_rows(version, _param_uuid(version, "renamed"))] == lines
        assert _line_prepares(version, "renamed") == ['"ONE"', '"TWO"']

    def test_delete_removes_the_param_and_its_lines(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-delete", {"prepare": '"ONE"'}, {"prepare": '"TWO"'})

        resp = app.post(reverse("param-delete", args=[version.dataset_id, version.pk, "case", "result"]))

        assert resp.status_code == 302
        assert _param_element(version, "result") is None
        assert _line_rows(version, _param_uuid(version, "result")) == []

    def test_a_released_version_gets_no_param_write(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = _param_version("url-param-released", {"prepare": '"ONE"'})
        Version.objects.filter(pk=version.pk).update(draft=False, status=VersionStatus.PRE_RELEASE)

        app.post(reverse("param-delete", args=[version.dataset_id, version.pk, "case", "result"]))

        assert _param_element(version, "result") is not None


class TestResourcePageParams:
    """The resource page lists the params of its element, with their lines, and links them by the new routes (spec 6.9, D-014)."""

    def _page_version(self, slug: str) -> Version:
        version = _param_version(slug, {"prepare": '"ONE"'})
        _param_legacy_rows_removed(version)
        write_param(
            version,
            _distribution_uuid(version),
            "result",
            param_line_values(['"ONE"', '"TWO"', '"THREE"'], title="Rezultatas"),
            param=_param_uuid(version, "result"),
        )
        return version

    def _distribution(self, version: Version) -> DatasetDistribution:
        return DatasetDistribution.objects.get(dataset_id=version.dataset_id, metadata_version=version)

    def test_the_page_lists_the_lines_of_a_saved_param_in_order_with_the_new_links(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = self._page_version("url-page-lines")
        distribution = self._distribution(version)
        distribution.is_parameterized = True
        distribution.save()

        page = app.get(distribution.get_absolute_url())
        text = page.html.get_text()

        assert text.index('"ONE"') < text.index('"TWO"') < text.index('"THREE"')
        base = f"/datasets/{version.dataset_id}/versions/{version.pk}/resource/case/params/"
        assert page.html.find("a", href=base + "result/change/") is not None
        assert page.html.find("form", action=base + "result/delete/") is not None
        assert page.html.find("a", href=base + "add/") is not None
        assert not re.search(r"/params/\d", page.text)

    def test_the_page_reads_no_legacy_param_row(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        version = self._page_version("url-page-no-legacy")
        distribution = self._distribution(version)
        distribution.is_parameterized = True
        distribution.save()
        before = (
            Param.objects.filter(metadata_version=version).count(),
            Metadata.objects.filter(metadata_version=version).count(),
        )

        app.get(distribution.get_absolute_url())

        after = (
            Param.objects.filter(metadata_version=version).count(),
            Metadata.objects.filter(metadata_version=version).count(),
        )
        assert before[0] == 0
        assert after == before

    def test_a_resource_with_no_version_renders_with_no_param_link(self, app: DjangoTestApp):
        app.set_user(UserFactory(is_staff=True))
        distribution = DatasetDistributionFactory(is_parameterized=True, metadata_version=None)

        resp = app.get(distribution.get_absolute_url())

        assert resp.status_code == 200
        assert "Naujas parametras" not in resp.text
