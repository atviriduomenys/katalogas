import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils.html import escape
from django_webtest import DjangoTestApp

from vitrina.structure.factories import (
    VersionFactory,
    ModelFactory,
    MetadataFactory,
    PropertyFactory,
    EnumFactory,
)
from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_enum_element import ACTIVE, INACTIVE, _enum, _property
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.structure.forms import EnumForm, ModelChoiceTypeField
from vitrina.structure.models import (
    EnumItem,
    EnumItemElement,
    Metadata,
    Model,
    Property,
    PropertyElement,
    VersionElement,
)
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def model() -> Model:
    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version)
    dataset = version.dataset
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )

    return model


@pytest.fixture
def string_property(model: Model) -> Property:
    prop = PropertyFactory(model=model, metadata_version=model.metadata_version)
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=model.dataset,
        name="prop",
        type="string",
        metadata_version=model.metadata_version,
    )

    return prop


@pytest.fixture
def integer_property(model: Model) -> Property:
    prop = PropertyFactory(model=model, metadata_version=model.metadata_version)
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=model.dataset,
        name="prop",
        type="integer",
        metadata_version=model.metadata_version,
    )

    return prop


@pytest.fixture
def boolean_property(model: Model) -> Property:
    prop = PropertyFactory(model=model, metadata_version=model.metadata_version)
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=model.dataset,
        name="prop",
        type="boolean",
        metadata_version=model.metadata_version,
    )

    return prop


class TestEnumForm:
    @pytest.mark.parametrize(
        "given_value, saved_value",
        [
            ("'First'", "'First'"),
            ('"First"', '"First"'),
        ],
    )
    def test_creating_string_enum_stores_quoted_value_as_is(
        self, app: DjangoTestApp, string_property: Property, given_value: str, saved_value: str
    ):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        version = string_property.metadata_version
        model = string_property.model
        dataset = model.dataset

        enum = EnumFactory(
            content_type=ContentType.objects.get_for_model(string_property),
            object_id=string_property.pk,
            metadata_version=version,
        )

        form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, model.name, string_property.name])).forms[
            "enum-form"
        ]
        form["value"] = given_value
        form["source"] = "TEST"
        form["access"] = Metadata.OPEN
        form["title"] = "Test value"
        form["description"] = "For testing"
        resp = form.submit()

        assert resp.url == string_property.get_absolute_url()
        enum_item_metadata = enum.enumitem_set.all().first().metadata.first()
        assert enum_item_metadata.prepare == saved_value

    def test_cannot_create_enum_item_if_value_already_exists(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        version = _enum_import("enum-dup-create", items=(FIRST_ITEM,), keep_metadata=True)
        model, prop = _routed(version)

        form = app.get(reverse("enum-create", args=[version.dataset.pk, version.pk, model.name, prop.name])).forms[
            "enum-form"
        ]
        form["value"] = '"First"'
        form["source"] = "TEST"
        form["access"] = Metadata.OPEN
        form["title"] = "Test value"
        form["description"] = "For testing"
        resp = form.submit()

        form = resp.context["form"]
        assert not form.is_valid()
        assert form.errors == {"value": ['Galima reikšmė ""First"" su reikšme šaltinyje "TEST" jau egzistuoja.']}

    def test_cannot_update_enum_item_if_value_already_exists(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        version = _enum_import("enum-dup-update", items=(FIRST_ITEM, SECOND_ITEM), keep_metadata=True)
        model, prop = _routed(version)
        enum_item2 = EnumItem.objects.get(enum__object_id=prop.pk, metadata__prepare='"Second"')

        form = app.get(
            reverse("enum-update", args=[version.dataset.pk, version.pk, model.name, prop.name, enum_item2.pk])
        ).forms["enum-form"]
        form["source"] = "TEST"
        form["value"] = '"First"'
        resp = form.submit()

        form = resp.context["form"]
        assert not form.is_valid()
        assert form.errors == {"value": ['Galima reikšmė ""First"" su reikšme šaltinyje "TEST" jau egzistuoja.']}

    def test_enum_item_value_unique_check_excludes_current_item(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        version = _enum_import("enum-own-update", items=(FIRST_ITEM,), keep_metadata=True)
        model, prop = _routed(version)
        enum_item = EnumItem.objects.get(enum__object_id=prop.pk, metadata__prepare='"First"')

        form = app.get(
            reverse("enum-update", args=[version.dataset.pk, version.pk, model.name, prop.name, enum_item.pk])
        ).forms["enum-form"]
        form["value"] = '"First2"'
        resp = form.submit()

        assert resp.url == prop.get_absolute_url()

    def test_enum_item_uniqueness_check_checks_both_source_and_value(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        version = _enum_import("enum-both-create", items=(FIRST_ITEM,), keep_metadata=True)
        model, prop = _routed(version)

        form = app.get(reverse("enum-create", args=[version.dataset.pk, version.pk, model.name, prop.name])).forms[
            "enum-form"
        ]
        form["value"] = '"First"'  # Same as existing item
        form["source"] = "TEST2"  # Different from existing item
        form["access"] = Metadata.OPEN
        form["title"] = "Test value"
        form["description"] = "For testing"
        resp = form.submit()

        assert resp.url == prop.get_absolute_url()


@pytest.mark.django_db
class TestModelChoiceTypeFieldXSS:
    def test_label_from_instance_escapes_name_and_description(self):
        xss_payload = "<script>alert('xss')</script>"

        version = VersionFactory()
        model = ModelFactory(dataset=version.dataset, metadata_version=version)
        MetadataFactory(
            content_type=ContentType.objects.get_for_model(model),
            object_id=model.pk,
            dataset=version.dataset,
            name=xss_payload,
            description=xss_payload,
            metadata_version=version,
        )

        field = ModelChoiceTypeField(queryset=Model.objects.all())
        result = field.label_from_instance(model)

        assert xss_payload not in str(result)
        assert escape(xss_payload) in str(result)


def _uuid_of(version, element_model, **lookup) -> str:
    element = element_model.objects.get(**lookup)
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(element_model), current_id=element.pk
    ).uuid


def _enum_import(
    slug: str,
    prop_cells: dict | None = None,
    model_cells: dict | None = None,
    items=(ACTIVE, INACTIVE),
    keep_metadata: bool = False,
):
    """A version with the enum `size` of a property `size`, read from its element rows.

    Without `keep_metadata` there is no `Metadata` row, so the form cannot read one. The views still route by the
    legacy names, so the view tests keep them. An item with a visibility raises the property and the model to it
    (6.9), so the visibility tests give none.
    """
    rows = [
        *_model("Person", title="A", **(model_cells or {})),
        _property("size", **(prop_cells or {})),
        *_enum("", *items),
    ]
    version = _import(_dataset(_name(slug)), _csv(_name(slug), rows=rows))
    if not keep_metadata:
        Metadata.objects.filter(metadata_version=version).delete()
    return version


def _routed(version):
    """The legacy model and property of the imported `size`, which the views find by name."""
    model = Model.objects.get(dataset=version.dataset, metadata_version=version)
    return model, Property.objects.get(model=model, metadata__name="size", metadata_version=version)


PLAIN_ITEM = {"prepare": '"OLD"', "title": "Senas"}
FIRST_ITEM = {
    "prepare": '"First"',
    "source": "TEST",
    "access": "open",
    "title": "Test value",
    "description": "For testing",
}
SECOND_ITEM = {
    "prepare": '"Second"',
    "source": "TEST2",
    "access": "open",
    "title": "Test value",
    "description": "For testing",
}
UPDATE_ITEM = {"prepare": "1", "source": "TEST", "access": "open", "title": "Test value", "description": "For testing"}


class TestEnumFormReadsElementRows:
    """The enum form reads the item row and the property row of the version (spec 5.9, 6.9; task 35-1-02c)."""

    def test_initial_values_are_the_given_values_of_the_item_row(self):
        version = _enum_import("enum-initial")
        form = EnumForm(
            None,
            version,
            _uuid_of(version, PropertyElement, name="size"),
            item_uuid=_uuid_of(version, EnumItemElement, prepare='"ACTIVE"'),
        )

        assert form.initial["value"] == '"ACTIVE"'
        assert form.initial["source"] == "src"
        assert form.initial["title"] == "Aktyvus"
        assert form.initial["description"] == "Galioja"
        assert form.initial["access"] == 2
        assert form.initial["visibility"] == 3
        assert form.initial["eli"] == "https://a.example/law"
        assert form.initial["status"].codename == "completed"

    def test_a_value_that_is_only_implied_leaves_the_field_empty_and_shows_it_as_placeholder(self):
        version = _enum_import("enum-implied")
        item_uuid = _uuid_of(version, EnumItemElement, prepare='"ACTIVE"')
        row = VersionElement.objects.get(version=version, uuid=item_uuid)
        EnumItemElement.objects.filter(pk=row.current_id).update(source="", access="")
        VersionElement.objects.filter(pk=row.pk).update(implied={"source": "derived", "access": "open"})

        form = EnumForm(None, version, _uuid_of(version, PropertyElement, name="size"), item_uuid=item_uuid)

        assert form.initial["source"] == ""
        assert form.fields["source"].widget.attrs["placeholder"] == "derived"
        assert form.initial["access"] is None
        assert form.fields["access"].choices[0] == ("", "open")

    def test_value_is_not_unique_among_the_items_of_the_list_in_the_version(self):
        version = _enum_import("enum-unique")
        prop_uuid = _uuid_of(version, PropertyElement, name="size")
        data = {"value": '"ACTIVE"', "source": "src", "visibility": "None"}

        assert not EnumForm(None, version, prop_uuid, data=data).is_valid()
        assert "value" in EnumForm(None, version, prop_uuid, data=data).errors

    def test_an_item_does_not_clash_with_its_own_row(self):
        version = _enum_import("enum-own")
        prop_uuid = _uuid_of(version, PropertyElement, name="size")
        item_uuid = _uuid_of(version, EnumItemElement, prepare='"ACTIVE"')
        data = {"value": '"ACTIVE"', "source": "src", "visibility": "None"}

        form = EnumForm(None, version, prop_uuid, item_uuid=item_uuid, data=data)

        assert form.is_valid(), form.errors

    def test_visibility_is_checked_against_the_property_row(self):
        version = _enum_import("enum-vis-prop", prop_cells={"visibility": "protected"}, items=(PLAIN_ITEM,))
        prop_uuid = _uuid_of(version, PropertyElement, name="size")

        too_high = EnumForm(None, version, prop_uuid, data={"value": '"NEW"', "visibility": "3"})
        assert not too_high.is_valid()
        assert "visibility" in too_high.errors

        same = EnumForm(None, version, prop_uuid, data={"value": '"NEW"', "visibility": "1"})
        assert same.is_valid(), same.errors

    def test_visibility_is_checked_against_the_model_row_when_the_property_has_none(self):
        version = _enum_import("enum-vis-model", model_cells={"visibility": "protected"}, items=(PLAIN_ITEM,))
        prop_uuid = _uuid_of(version, PropertyElement, name="size")

        form = EnumForm(None, version, prop_uuid, data={"value": '"NEW"', "visibility": "3"})

        assert not form.is_valid()
        assert "visibility" in form.errors
