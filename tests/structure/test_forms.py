import pytest
from django import forms
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import translation
from django.utils.html import escape
from django_webtest import DjangoTestApp

from vitrina.structure.factories import (
    VersionFactory,
    ModelFactory,
    PropertyFactory,
    EnumFactory,
    PrefixFactory,
)
from tests.structure.helpers import add_distribution_element, add_header_element
from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_base_element import BASE as BASE_CELLS
from tests.structure.test_element_rows import add_element, add_model, add_property
from tests.structure.test_enum_element import ACTIVE, INACTIVE, _enum, _property
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.test_param_element import _resource_with_param
from vitrina.structure.element_reads import model_elements, version_property_elements
from vitrina.structure.forms import (
    EnumForm,
    ModelChoiceTypeField,
    ModelCreateForm,
    ModelScopeForm,
    ModelUpdateForm,
    ParamForm,
    PropertyForm,
)
from vitrina.structure.models import (
    EnumItemElement,
    Metadata,
    Model,
    ModelElement,
    ModelScopeElement,
    ParamElement,
    ParamItemElement,
    Prefix,
    Property,
    PropertyElement,
    VersionElement,
)
from vitrina.datasets.factories import DatasetFactory
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def model() -> Model:
    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-test")
    add_model(version, "m-test", "test/dataset/TestModel")
    add_header_element(version, "test/dataset")

    return model


@pytest.fixture
def string_property(model: Model) -> Property:
    prop = PropertyFactory(model=model, metadata_version=model.metadata_version, element_uuid="p-string")
    add_property(model.metadata_version, "p-string", model.element_uuid, "prop", type="string")

    return prop


@pytest.fixture
def integer_property(model: Model) -> Property:
    prop = PropertyFactory(model=model, metadata_version=model.metadata_version, element_uuid="p-integer")
    add_property(model.metadata_version, "p-integer", model.element_uuid, "prop", type="integer")

    return prop


@pytest.fixture
def boolean_property(model: Model) -> Property:
    prop = PropertyFactory(model=model, metadata_version=model.metadata_version, element_uuid="p-boolean")
    add_property(model.metadata_version, "p-boolean", model.element_uuid, "prop", type="boolean")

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
        enum_item = enum.enumitem_set.all().first()
        assert enum_item.element_uuid
        assert _uuid_of(version, EnumItemElement, prepare=saved_value) == enum_item.element_uuid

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
        item_uuid = _uuid_of(version, EnumItemElement, prepare='"Second"')

        form = app.get(
            reverse("enum-update", args=[version.dataset.pk, version.pk, model.name, prop.name, item_uuid])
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
        item_uuid = _uuid_of(version, EnumItemElement, prepare='"First"')

        form = app.get(
            reverse("enum-update", args=[version.dataset.pk, version.pk, model.name, prop.name, item_uuid])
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
        model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-xss")
        add_model(version, "m-xss", "XssModel", description=xss_payload)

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
    """The legacy model and property of the imported `size`, which the views find by its element key (D-065)."""
    model = Model.objects.get(dataset=version.dataset, metadata_version=version)
    key = _uuid_of(version, PropertyElement, name="size", model_uuid=model.element_uuid)
    return model, Property.objects.get(model=model, metadata_version=version, element_uuid=key)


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


def _model_import(slug: str, model_cells: dict | None = None, rows=(), prefixes: int = 0):
    """A version with the model `Person` (its row has `model_cells`), read from its element rows, and no `Metadata` row."""
    rows = [*_model("Person", **{"title": "A", **(model_cells or {})}), *rows]
    version = _import(_dataset(_name(slug)), _csv(_name(slug), rows=rows, prefixes=prefixes))
    Metadata.objects.filter(metadata_version=version).delete()
    Prefix.objects.filter(metadata_version=version).delete()
    return version


def _model_uuid(version) -> str:
    return _uuid_of(version, ModelElement, name__endswith="/Person")


class TestModelFormsReadElementRows:
    """The model forms read the model row, its base row and the property rows of the version (spec 5.9, 6.2; task 35-1-02c)."""

    def test_update_form_shows_the_given_values_of_the_model_row(self):
        version = _model_import(
            "model-given", {"level": "3", "visibility": "protected", "eli": "https://a.example/law"}
        )
        form = ModelUpdateForm(None, version.dataset, version, model_uuid=_model_uuid(version))

        assert form.initial["name"] == "Person"
        assert form.initial["title"] == "A"
        assert form.initial["level"] == 3
        assert form.initial["visibility"] == 1
        assert form.initial["eli"] == "https://a.example/law"

    def test_a_value_that_is_only_implied_leaves_the_field_empty_and_is_the_placeholder(self):
        version = _model_import("model-implied", {"title": ""})
        model_uuid = _model_uuid(version)
        VersionElement.objects.filter(version=version, uuid=model_uuid).update(implied={"title": "Derived", "level": 2})

        form = ModelUpdateForm(None, version.dataset, version, model_uuid=model_uuid)

        assert form.initial["title"] == ""
        assert form.fields["title"].widget.attrs["placeholder"] == "Derived"
        assert form.initial["level"] == "None"
        assert form.fields["level"].choices[0][0] == ""

    def test_a_uri_that_is_only_implied_shows_its_concept_as_the_placeholder(self):
        version = _model_import("model-implied-uri", {"uri": ""})
        model_uuid = _model_uuid(version)
        concept = "/def/datasets/gov/t41/Person"
        implied = {"object": "/id/datasets/gov/t41/Person", "concept": concept}
        VersionElement.objects.filter(version=version, uuid=model_uuid).update(implied={"uri": implied})

        form = ModelUpdateForm(None, version.dataset, version, model_uuid=model_uuid)

        assert form.initial["uri"] == ""
        assert form.fields["uri"].widget.attrs["placeholder"] == concept

    def test_base_level_comes_from_the_base_row(self):
        version = _model_import(
            "model-base-level",
            rows=[
                {"base": "Person", **BASE_CELLS},
                *_model("Child", title="C"),
            ],
        )
        child_uuid = _uuid_of(version, ModelElement, name__endswith="/Child")
        Metadata.objects.filter(metadata_version=version).delete()

        form = ModelUpdateForm(None, version.dataset, version, model_uuid=child_uuid)

        assert form.initial["base_level"] == 2

    def test_model_name_is_taken_by_another_model_of_the_version(self):
        version = _model_import("model-name-taken", rows=_model("Other", title="O"))
        data = {"name": "Other", "level": "None", "visibility": "None", "base_ref": [], "ref": []}

        create = ModelCreateForm(None, version.dataset, version, data=data)
        assert not create.is_valid()
        assert "name" in create.errors

        own = ModelUpdateForm(
            None,
            version.dataset,
            version,
            model_uuid=_uuid_of(version, ModelElement, name__endswith="/Other"),
            data=data,
        )
        assert "name" not in own.errors

    def test_uri_prefix_is_known_when_the_version_has_it(self):
        version = _model_import("model-prefix", prefixes=1)
        data = {"name": "Other", "uri": "p0:thing", "level": "None", "visibility": "None", "base_ref": [], "ref": []}

        form = ModelCreateForm(None, version.dataset, version, data=data)

        assert "uri" not in form.errors
        assert not Prefix.objects.filter(metadata_version=version).exists()

    def test_uri_prefix_that_only_a_legacy_prefix_row_has_is_refused(self):
        version = _model_import("model-legacy-prefix")
        PrefixFactory(name="legacy", metadata_version=version)
        data = {
            "name": "Other",
            "uri": "legacy:thing",
            "level": "None",
            "visibility": "None",
            "base_ref": [],
            "ref": [],
        }

        form = ModelCreateForm(None, version.dataset, version, data=data)

        assert "uri" in form.errors

    def test_prepare_checks_the_properties_of_the_model_row(self):
        version = _model_import("model-prepare", rows=[{"property": "size", "type": "integer"}])
        model_uuid = _model_uuid(version)
        data = {
            "name": "Other",
            "prepare": "bind(size)",
            "level": "None",
            "visibility": "None",
            "base_ref": [],
            "ref": [],
        }

        ok = ModelUpdateForm(None, version.dataset, version, model_uuid=model_uuid, data=data)
        assert "prepare" not in ok.errors

        data["prepare"] = "bind(missing)"
        bad = ModelUpdateForm(None, version.dataset, version, model_uuid=model_uuid, data=data)
        assert "prepare" in bad.errors


def _property_import(slug: str, prop_cells: dict | None = None, model_cells: dict | None = None, prefixes: int = 0):
    """A version with the property `size` of the model `Person`, read from its element rows, and no `Metadata` row."""
    return _model_import(
        slug,
        model_cells,
        rows=[_property("size", **{"type": "integer", **(prop_cells or {})})],
        prefixes=prefixes,
    )


def _property_form(version, model_uuid: str, prop_uuid: str | None = None, data=None) -> PropertyForm:
    return PropertyForm(None, version, model_uuid, property_uuid=prop_uuid, data=data)


class TestPropertyFormReadsElementRows:
    """The property form reads the property row and its model row of the version (spec 5.9, 6.2; task 35-1-02c)."""

    def test_initial_values_are_the_given_values_of_the_property_row(self):
        version = _property_import(
            "prop-given",
            {
                "level": "3",
                "source": "src",
                "title": "Dydis",
                "visibility": "protected",
                "access": "open",
                "eli": "https://a.example/law",
            },
        )
        form = _property_form(version, _model_uuid(version), _uuid_of(version, PropertyElement, name="size"))

        assert form.initial["name"] == "size"
        assert form.initial["type"] == "integer"
        assert form.initial["level"] == 3
        assert form.initial["source"] == "src"
        assert form.initial["title"] == "Dydis"
        assert form.initial["visibility"] == 1
        assert form.initial["access"] == 3
        assert form.initial["eli"] == "https://a.example/law"

    def test_a_value_that_is_only_implied_leaves_the_field_empty_and_is_the_placeholder(self):
        version = _property_import("prop-implied", {"title": ""})
        prop_uuid = _uuid_of(version, PropertyElement, name="size")
        VersionElement.objects.filter(version=version, uuid=prop_uuid).update(implied={"title": "Derived"})

        form = _property_form(version, _model_uuid(version), prop_uuid)

        assert form.initial["title"] == ""
        assert form.fields["title"].widget.attrs["placeholder"] == "Derived"

    def test_an_implied_translation_with_no_text_is_no_placeholder(self):
        version = _property_import("prop-implied-empty-title")
        prop_uuid = _uuid_of(version, PropertyElement, name="size")
        VersionElement.objects.filter(version=version, uuid=prop_uuid).update(
            implied={"title": {"en": None, "lt": None}, "description": {"en": None, "lt": None}}
        )

        form = _property_form(version, _model_uuid(version), prop_uuid)

        assert form.initial["title"] == ""
        assert "placeholder" not in form.fields["title"].widget.attrs
        assert "placeholder" not in form.fields["description"].widget.attrs

    def test_an_implied_translation_with_text_is_the_placeholder_in_the_active_language(self):
        version = _property_import("prop-implied-description")
        prop_uuid = _uuid_of(version, PropertyElement, name="size")
        implied = {"en": "Size in bytes", "lt": "Dydis baitais"}
        VersionElement.objects.filter(version=version, uuid=prop_uuid).update(implied={"description": implied})

        with translation.override("lt"):
            form = _property_form(version, _model_uuid(version), prop_uuid)
        assert form.fields["description"].widget.attrs["placeholder"] == "Dydis baitais"

        with translation.override("en"):
            form = _property_form(version, _model_uuid(version), prop_uuid)
        assert form.fields["description"].widget.attrs["placeholder"] == "Size in bytes"

    def test_visibility_is_checked_against_the_model_row(self):
        version = _property_import("prop-vis", model_cells={"visibility": "protected"})
        model_uuid = _model_uuid(version)

        too_high = _property_form(
            version, model_uuid, data={"name": "size", "type": "integer", "visibility": "3", "ref_props": []}
        )
        assert "visibility" in too_high.errors

        same = _property_form(
            version, model_uuid, data={"name": "size", "type": "integer", "visibility": "1", "ref_props": []}
        )
        assert "visibility" not in same.errors

    def test_prepare_checks_the_properties_of_the_model_row(self):
        version = _property_import("prop-prepare")
        model_uuid = _model_uuid(version)
        data = {"name": "other", "type": "integer", "prepare": "bind(size)", "ref_props": [], "visibility": "None"}

        assert "prepare" not in _property_form(version, model_uuid, data=data).errors

        data["prepare"] = "bind(missing)"
        assert "prepare" in _property_form(version, model_uuid, data=data).errors

    def test_uri_prefix_is_known_when_the_version_has_it(self):
        version = _property_import("prop-prefix", prefixes=1)
        data = {"name": "other", "type": "integer", "uri": "p0:thing", "ref_props": [], "visibility": "None"}

        assert "uri" not in _property_form(version, _model_uuid(version), data=data).errors


class TestParamFormReadsElementRows:
    """The param form shows the lines of the param, in order (spec 6.9, one param with lines; task 35-1-02c)."""

    def _param(self, *lines: dict):
        version = _import(
            _dataset(_name("param-lines")),
            _csv(_name("param-lines"), rows=_resource_with_param("case", "result", *lines)),
        )
        Metadata.objects.filter(metadata_version=version).delete()
        return version

    def test_a_param_with_three_lines_shows_the_lines_in_order(self):
        version = self._param({"prepare": '"ONE"'}, {"prepare": '"TWO"'}, {"prepare": '"THREE"'})

        form = ParamForm(metadata_version=version, param_uuid=_uuid_of(version, ParamElement, name="result"))

        assert form.initial["name"] == "result"
        assert form.initial["prepare"] == '"ONE"\n"TWO"\n"THREE"'

    def test_the_lines_follow_their_index_in_the_version(self):
        version = self._param({"prepare": '"ONE"'}, {"prepare": '"TWO"'}, {"prepare": '"THREE"'})
        one, three = (_uuid_of(version, ParamItemElement, prepare=prepare) for prepare in ('"ONE"', '"THREE"'))
        VersionElement.objects.filter(version=version, uuid=one).update(index=9)
        VersionElement.objects.filter(version=version, uuid=three).update(index=0)

        form = ParamForm(metadata_version=version, param_uuid=_uuid_of(version, ParamElement, name="result"))

        assert form.initial["prepare"].split("\n") == ['"THREE"', '"TWO"', '"ONE"']


@pytest.mark.parametrize("form_class", [ModelCreateForm, ModelUpdateForm, PropertyForm, ModelScopeForm])
def test_structure_forms_are_plain_forms_not_model_forms(form_class):
    """The structure forms have no `Metadata` model (spec 6.9): the views read their cleaned data (A14)."""
    assert not issubclass(form_class, forms.ModelForm)


@pytest.mark.django_db
def test_model_scope_form_takes_the_dataset_and_has_no_model_id():
    dataset = DatasetFactory()

    form = ModelScopeForm(UserFactory(is_staff=True), dataset)

    assert form.initial["dataset_id"] == dataset.pk
    assert "model_id" not in form.fields


def _model_rows(version) -> int:
    return VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(ModelElement), current_id__isnull=False
    ).count()


class TestModelFormDistributionName:
    """A distribution whose name the draft already holds is a form error on the model form (spec 6.2, D-049)."""

    def _version_with_distribution(self, slug: str):
        version = _model_import(slug)
        add_distribution_element(version, "taken")
        return version, DatasetDistributionFactory(dataset=version.dataset, name="taken")

    def test_create_form_refuses_a_distribution_whose_name_the_draft_holds(self):
        version, distribution = self._version_with_distribution("model-dist-clash")
        data = {"name": "Other", "level": "None", "visibility": "None", "base_ref": [], "ref": []}
        data["distribution"] = distribution.pk

        form = ModelCreateForm(None, version.dataset, version, data=data)

        assert not form.is_valid()
        assert "distribution" in form.errors
        assert _model_rows(version) == 1

    def test_update_form_keeps_the_distribution_the_model_already_has(self):
        version = _model_import("model-dist-own")
        model_uuid = _model_uuid(version)
        row = add_distribution_element(version, "own")
        distribution = DatasetDistributionFactory(dataset=version.dataset, name="own", element_uuid=row.uuid)
        data = {"name": "Person", "level": "None", "visibility": "None", "base_ref": [], "ref": []}
        data["distribution"] = distribution.pk

        form = ModelUpdateForm(None, version.dataset, version, model_uuid=model_uuid, data=data)

        assert "distribution" not in form.errors


def _choice_data(**values) -> dict:
    """A model form POST with the required choices empty, and `values` as the chosen fields."""
    return {"name": "Child", "level": "None", "visibility": "None", "base_ref": [], "ref": [], **values}


class TestChoiceFieldsTakeTheElementUuid:
    """The Model and Property choice fields take the element uuid of the version, not a legacy pk (D-084)."""

    def test_choices_are_the_element_rows_of_the_version(self):
        version = _model_import(
            "choice-querysets", rows=[*_model("Place", title="P"), _property("code", type="string")]
        )
        model_uuid = _model_uuid(version)

        create = ModelCreateForm(None, version.dataset, version)
        update = ModelUpdateForm(None, version.dataset, version, model_uuid=model_uuid)
        prop = _property_form(version, model_uuid)

        assert create.fields["base"].queryset.model is ModelElement
        assert set(create.fields["base"].queryset) == set(model_elements(version))
        assert create.fields["base_ref"].queryset.model is PropertyElement
        assert set(update.fields["ref"].queryset) == set(version_property_elements(version))
        assert prop.fields["ref"].queryset.model is ModelElement
        assert set(prop.fields["ref_props"].queryset) == set(version_property_elements(version))

    def test_a_base_is_saved_by_the_element_uuid_of_the_base_model(self):
        version = _model_import("choice-base-uuid", rows=_model("Place", title="P"))
        place = _uuid_of(version, ModelElement, name__endswith="/Place")

        form = ModelCreateForm(None, version.dataset, version, data=_choice_data(base=place))

        assert form.is_valid(), form.errors
        assert form.cleaned_data["base"].uuid == place

    def test_a_base_given_by_the_legacy_pk_of_another_version_is_refused(self):
        other = _model_import("choice-base-other")
        version = _model_import("choice-base-here", rows=_model("Place", title="P"))
        legacy_pk = Model.objects.get(metadata_version=other).pk

        form = ModelCreateForm(None, version.dataset, version, data=_choice_data(base=str(legacy_pk)))

        assert "base" in form.errors

    def test_update_form_shows_the_element_uuid_of_the_base_model(self):
        version = _model_import(
            "choice-base-initial",
            rows=[{"base": "Person", **BASE_CELLS}, *_model("Child", title="C")],
        )
        child_uuid = _uuid_of(version, ModelElement, name__endswith="/Child")
        legacy = Model.objects.get(metadata_version=version, element_uuid=child_uuid)

        form = ModelUpdateForm(None, version.dataset, version, model_uuid=child_uuid, legacy=legacy)

        assert form.initial["base"] == _model_uuid(version)

    def test_a_reference_is_saved_by_element_uuids_and_a_legacy_pk_is_refused(self):
        version = _model_import("choice-prop-ref", rows=[*_model("Place", title="P"), _property("code", type="string")])
        place = _uuid_of(version, ModelElement, name__endswith="/Place")
        code = _uuid_of(version, PropertyElement, name="code")
        data = {
            "dataset_id": version.dataset.pk,
            "name": "ref_field",
            "type": "ref",
            "ref": place,
            "ref_props": [code],
            "level": "None",
            "visibility": "None",
        }
        legacy_pk = Model.objects.get(metadata_version=version, element_uuid=place).pk

        form = _property_form(version, _model_uuid(version), data=data)
        assert form.is_valid(), form.errors
        assert form.cleaned_data["ref"].uuid == place
        assert [row.uuid for row in form.cleaned_data["ref_props"]] == [code]

        refused = _property_form(version, _model_uuid(version), data={**data, "ref": str(legacy_pk)})
        assert "ref" in refused.errors


class TestRequiredFieldsAreNotFilledByImpliedValues:
    """A required field must be given: an implied value does not satisfy it (spec 5.9, task 53)."""

    def test_a_required_property_type_with_only_an_implied_type_fails_validation(self):
        version = _property_import("prop-required-implied")
        prop_uuid = _uuid_of(version, PropertyElement, name="size")
        VersionElement.objects.filter(version=version, uuid=prop_uuid).update(implied={"type": "string"})
        data = {"name": "size", "type": "", "visibility": "None", "ref_props": []}

        form = _property_form(version, _model_uuid(version), prop_uuid, data=data)

        assert not form.is_valid()
        assert "type" in form.errors

    def test_a_required_scope_prepare_with_only_an_implied_prepare_fails_validation(self):
        version = _model_import("scope-required-implied")
        model_uuid = _model_uuid(version)
        scope = ModelScopeElement.objects.create(
            uuid="s-required", name="ids", ref="ids", prepare="", model_uuid=model_uuid
        )
        add_element(version, scope, "s-required", parent_uuid=model_uuid)
        VersionElement.objects.filter(version=version, uuid="s-required").update(implied={"prepare": "select(id)"})
        data = {"dataset_id": version.dataset.pk, "ref": "ids", "prepare": ""}

        form = ModelScopeForm(None, version.dataset, version=version, model_uuid=model_uuid, data=data)

        assert not form.is_valid()
        assert "prepare" in form.errors
