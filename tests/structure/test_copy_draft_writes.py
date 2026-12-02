"""The structure routes write on a draft made by `create_draft`, which has element rows and no legacy rows (D-044).

The first edit of a released element forks it, and the parent keeps its rows. The legacy part of a write is skipped when
its legacy row is missing, and no legacy row is created.
"""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_enum_element import ACTIVE, INACTIVE, _enum, _property, _released
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.test_model_scope_element import _scope, _scoped
from vitrina.structure.models import (
    BaseElement,
    EnumItemElement,
    Metadata,
    Model,
    ModelElement,
    ModelScopeElement,
    PropertyElement,
    Version,
    VersionElement,
)
from vitrina.structure.services import create_draft
from vitrina.users.factories import UserFactory


def _copy_of_released(slug: str, rows: list) -> tuple:
    """A released version with `rows` (legacy and element rows), and its copy: a draft with no legacy rows."""
    dataset = _dataset(_name(slug))
    released = _released(_import(dataset, _csv(_name(slug), rows=rows)))
    draft = create_draft(dataset, released)
    assert not Metadata.objects.filter(metadata_version=draft).exists()
    return dataset, released, draft


def _current_id(version: Version, element_type: ContentType, uuid: str) -> int | None:
    return VersionElement.objects.get(version=version, element_type=element_type, uuid=uuid).current_id


def _current_row(version: Version, element_type: ContentType, uuid: str) -> VersionElement | None:
    return VersionElement.objects.filter(
        version=version, element_type=element_type, uuid=uuid, current_id__isnull=False
    ).first()


def _item_uuid(version: Version, prepare: str) -> str:
    element = EnumItemElement.objects.get(
        pk__in=VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(EnumItemElement)
        ).values("current_id"),
        prepare=prepare,
    )
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(EnumItemElement), current_id=element.pk
    ).uuid


def _uuid_of(version: Version, element_type: type, name: str) -> str:
    """The uuid of the current row of the element `name` (a model name is its last part, as the URLs take it)."""
    content_type = ContentType.objects.get_for_model(element_type)
    for row in VersionElement.objects.filter(version=version, element_type=content_type, current_id__isnull=False):
        if row.current.name.split("/")[-1] == name:
            return row.uuid
    raise LookupError(name)


@pytest.mark.django_db
def test_enum_item_create_on_a_copy_writes_the_item_row_and_no_legacy_row(app: DjangoTestApp):
    """A new item on a copy: the item row is written, the copy gets no legacy row (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released(
        "copy-enum-create", [*_model("Person", title="A"), _property("size"), *_enum("", ACTIVE)]
    )

    form = app.get(reverse("enum-create", args=[dataset.pk, draft.pk, "Person", "size"])).forms["enum-form"]
    form["value"] = '"NEW"'
    form["title"] = "Naujas"
    response = form.submit()

    assert response.status_code == 302
    element = EnumItemElement.objects.get(prepare='"NEW"')
    row = VersionElement.objects.get(
        version=draft, element_type=ContentType.objects.get_for_model(EnumItemElement), current_id=element.pk
    )
    assert row.previous_id is None
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_enum_item_update_on_a_copy_forks_only_that_item(app: DjangoTestApp):
    """An item of a released list, changed on a copy: the item forks, its list and its siblings keep their rows (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released(
        "copy-enum-update", [*_model("Person", title="A"), _property("size"), *_enum("", ACTIVE, INACTIVE)]
    )
    item_type = ContentType.objects.get_for_model(EnumItemElement)
    active, inactive = _item_uuid(draft, '"ACTIVE"'), _item_uuid(draft, '"INACTIVE"')
    before = _current_id(released, item_type, active)

    form = app.get(reverse("enum-update", args=[dataset.pk, draft.pk, "Person", "size", active])).forms["enum-form"]
    form["title"] = "Pakeistas"
    response = form.submit()

    assert response.status_code == 302
    assert _current_row(draft, item_type, active).current.translations.get(language_code="lt").title == "Pakeistas"
    assert _current_id(draft, item_type, active) != before
    assert _current_id(released, item_type, active) == before
    assert _current_id(draft, item_type, inactive) == _current_id(released, item_type, inactive)
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_enum_item_delete_on_a_copy_deletes_only_that_item(app: DjangoTestApp):
    """A released item, deleted on a copy: its row is deleted in the draft, the released version keeps it (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released(
        "copy-enum-delete", [*_model("Person", title="A"), _property("size"), *_enum("", ACTIVE, INACTIVE)]
    )
    item_type = ContentType.objects.get_for_model(EnumItemElement)
    active, inactive = _item_uuid(draft, '"ACTIVE"'), _item_uuid(draft, '"INACTIVE"')

    response = app.post(reverse("enum-delete", args=[dataset.pk, draft.pk, "Person", "size", active]))

    assert response.status_code == 302
    assert _current_id(draft, item_type, active) is None
    assert _current_id(released, item_type, active) is not None
    assert _current_id(draft, item_type, inactive) == _current_id(released, item_type, inactive)
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_scope_create_on_a_copy_writes_the_scope_row_and_no_legacy_row(app: DjangoTestApp):
    """A new scope on a copy: the scope row is written in the draft, no legacy row (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released("copy-scope-create", list(_model("Country", title="Šalis")))

    form = app.get(reverse("model-scope-create", args=[dataset.pk, draft.pk, "Country"])).forms["property-form"]
    form["ref"] = "ids"
    form["prepare"] = "select(id)"
    response = form.submit()

    assert response.status_code == 302
    scope_type = ContentType.objects.get_for_model(ModelScopeElement)
    [row] = VersionElement.objects.filter(version=draft, element_type=scope_type, current_id__isnull=False)
    assert (row.current.name, row.current.ref) == ("ids", "ids")
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_scope_update_on_a_copy_forks_only_the_scope(app: DjangoTestApp):
    """A released scope, changed on a copy: the scope forks, the model and the released scope keep their rows (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released(
        "copy-scope-update",
        _scoped("Country", _scope("ids", title="A"), title="Šalis"),
    )
    scope_type = ContentType.objects.get_for_model(ModelScopeElement)
    model_type = ContentType.objects.get_for_model(ModelElement)
    scope = _uuid_of(draft, ModelScopeElement, "ids")
    model = _uuid_of(draft, ModelElement, "Country")
    before = {"scope": _current_id(released, scope_type, scope), "model": _current_id(released, model_type, model)}

    form = app.get(reverse("model-scope-update", args=[dataset.pk, draft.pk, "Country", "ids"])).forms["property-form"]
    form["title"] = "Pakeistas"
    response = form.submit()

    assert response.status_code == 302
    assert _current_id(draft, scope_type, scope) != before["scope"]
    assert _current_id(released, scope_type, scope) == before["scope"]
    assert _current_id(draft, model_type, model) == before["model"]
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_scope_delete_on_a_copy_deletes_only_the_scope(app: DjangoTestApp):
    """A released scope, deleted on a copy: its row is deleted in the draft only (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released(
        "copy-scope-delete",
        _scoped("Country", _scope("ids", title="A"), title="Šalis"),
    )
    scope_type = ContentType.objects.get_for_model(ModelScopeElement)
    scope = _uuid_of(draft, ModelScopeElement, "ids")

    response = app.post(reverse("model-scope-delete", args=[dataset.pk, draft.pk, "Country", "ids"]))

    assert response.status_code == 302
    assert _current_id(draft, scope_type, scope) is None
    assert _current_id(released, scope_type, scope) is not None
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_property_create_on_a_copy_writes_the_property_row_and_no_legacy_row(app: DjangoTestApp):
    """A new property on a copy: the property row is written in the draft, no legacy row (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released("copy-prop-create", list(_model("Person", title="Asmuo")))

    form = app.get(reverse("property-create", args=[dataset.pk, draft.pk, "Person"])).forms["property-form"]
    form["name"] = "code"
    form["type"] = "string"
    response = form.submit()

    assert response.status_code == 302
    prop_type = ContentType.objects.get_for_model(PropertyElement)
    rows = VersionElement.objects.filter(version=draft, element_type=prop_type, current_id__isnull=False)
    assert sorted(row.current.name for row in rows) == ["code", "id"]  # the key `id` of the model was there before
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_property_update_on_a_copy_forks_only_the_property(app: DjangoTestApp):
    """A released property, changed on a copy: it forks, the model and the released property keep their rows (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released(
        "copy-prop-update", [*_model("Person", title="A"), _property("size", type="string")]
    )
    prop_type = ContentType.objects.get_for_model(PropertyElement)
    model_type = ContentType.objects.get_for_model(ModelElement)
    prop = _uuid_of(draft, PropertyElement, "size")
    model = _uuid_of(draft, ModelElement, "Person")
    before = {"prop": _current_id(released, prop_type, prop), "model": _current_id(released, model_type, model)}

    form = app.get(reverse("property-update", args=[dataset.pk, draft.pk, "Person", "size"])).forms["property-form"]
    form["title"] = "Pakeistas"
    response = form.submit()

    assert response.status_code == 302
    assert _current_id(draft, prop_type, prop) != before["prop"]
    assert _current_id(released, prop_type, prop) == before["prop"]
    assert _current_id(draft, model_type, model) == before["model"]
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_model_update_on_a_copy_forks_only_the_model(app: DjangoTestApp):
    """A released model, changed on a copy: it forks, its properties and the released model keep their rows (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released("copy-model-update", list(_model("Person", title="A")))
    model_type = ContentType.objects.get_for_model(ModelElement)
    model = _uuid_of(draft, ModelElement, "Person")
    before = _current_id(released, model_type, model)

    form = app.get(reverse("model-update", args=[dataset.pk, draft.pk, "Person"])).forms["model-form"]
    form["title"] = "Pakeistas"
    response = form.submit()

    assert response.status_code == 302
    assert _current_id(draft, model_type, model) != before
    assert _current_id(released, model_type, model) == before
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_model_delete_on_a_copy_deletes_the_model_row(app: DjangoTestApp):
    """A released model, deleted on a copy: its row is deleted in the draft, the released version keeps it (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released("copy-model-delete", list(_model("Person", title="A")))
    model_type = ContentType.objects.get_for_model(ModelElement)
    model = _uuid_of(draft, ModelElement, "Person")

    response = app.post(reverse("model-delete", args=[dataset.pk, draft.pk, "Person"]))

    assert response.status_code == 200
    assert _current_id(draft, model_type, model) is None
    assert _current_id(released, model_type, model) is not None
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_base_property_create_on_a_copy_writes_the_property_row_and_no_legacy_row(app: DjangoTestApp):
    """An inherited property added on a copy: its element row is written in the draft (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released(
        "copy-base-create", [*_model("Grand"), _property("code", type="string"), {"base": "Grand"}, *_model("Child")]
    )
    prop_type = ContentType.objects.get_for_model(PropertyElement)
    before = VersionElement.objects.filter(version=draft, element_type=prop_type, current_id__isnull=False).count()

    response = app.get(reverse("base-property-create", args=[dataset.pk, draft.pk, "Child", "code"]))

    assert response.status_code == 302
    assert (
        VersionElement.objects.filter(version=draft, element_type=prop_type, current_id__isnull=False).count()
        == before + 1
    )
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_base_property_delete_on_a_copy_deletes_only_its_own_row(app: DjangoTestApp):
    """An inherited property added in a draft, released, then removed on a copy (D-044)."""
    app.set_user(UserFactory(is_staff=True))
    slug = _name("copy-base-delete")
    dataset = _dataset(slug)
    rows = [*_model("Grand"), _property("code", type="string"), {"base": "Grand"}, *_model("Child")]
    first = _import(dataset, _csv(slug, rows=rows))
    app.get(reverse("base-property-create", args=[dataset.pk, first.pk, "Child", "code"]))
    released = _released(first)
    draft = create_draft(dataset, released)
    prop_type = ContentType.objects.get_for_model(PropertyElement)
    child = _uuid_of(draft, ModelElement, "Child")
    own = next(
        row.uuid
        for row in VersionElement.objects.filter(version=draft, element_type=prop_type, current_id__isnull=False)
        if row.current.model_uuid == child and row.current.name == "code"
    )
    before = _current_id(released, prop_type, own)

    response = app.get(reverse("base-property-delete", args=[dataset.pk, draft.pk, "Child", "code"]))

    assert response.status_code == 302
    assert _current_id(draft, prop_type, own) is None
    assert _current_id(released, prop_type, own) == before
    assert not Metadata.objects.filter(metadata_version=draft).exists()


@pytest.mark.django_db
def test_model_create_with_a_base_on_a_copy_writes_the_base_row_and_links_the_released_model(app: DjangoTestApp):
    """A base chosen on a copy: its element row is written in the draft, and its legacy row points to the released model (D-044, D-084)."""
    app.set_user(UserFactory(is_staff=True))
    dataset, released, draft = _copy_of_released("copy-base-model-create", list(_model("Person")))
    person = _uuid_of(draft, ModelElement, "Person")

    form = app.get(reverse("model-create", args=[dataset.pk, draft.pk])).forms["model-form"]
    form["name"] = "Child"
    form["base"].force_value(person)
    form.submit()

    child = Model.objects.get(metadata_version=draft, element_uuid=_uuid_of(draft, ModelElement, "Child"))
    assert child.base.model.metadata_version == released
    assert child.base.model.element_uuid == person
    assert _current_row(draft, ContentType.objects.get_for_model(BaseElement), child.base.element_uuid) is not None
    assert not Metadata.objects.filter(metadata_version=draft).exists()
