"""The model rows of the structure pages, read from the element rows of a version alone (spec 5.9, 6.2; task 35-1-2e).

No test here creates a `Metadata` row. The values come from `ModelElement`, `PropertyElement`, `BaseElement`, the copies
on `VersionElement`, and the implied values of `VersionElement.implied`.
"""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from tests.structure.helpers import metadata_of
from vitrina.classifiers.factories import StatusFactory
from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import VersionStatus
from vitrina.structure.element_rows import model_row, model_rows, property_row
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import (
    BaseElement,
    Metadata,
    Model,
    ModelElement,
    PrefixElement,
    Property,
    PropertyElement,
    VersionElement,
)


def add_element(version, element, uuid, *, index=None, implied=None, kind=None, parent_uuid=""):
    """The version row of `element`, as the writers make it (the copies are kept too)."""
    return VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(type(element)),
        uuid=uuid,
        name=element.name,
        parent_uuid=parent_uuid,
        current_id=element.pk,
        origin=version,
        index=index,
        implied=implied,
        kind=kind,
    )


def add_model(version, uuid, name, *, implied=None, kind=None, **values) -> ModelElement:
    element = ModelElement.objects.create(uuid=uuid, name=name, **values)
    add_element(version, element, uuid, implied=implied, kind=kind)
    return element


def add_property(version, uuid, model_uuid, name, **values) -> PropertyElement:
    element = PropertyElement.objects.create(uuid=uuid, name=name, model_uuid=model_uuid, **values)
    add_element(version, element, uuid, parent_uuid=model_uuid)
    return element


@pytest.fixture
def version():
    return VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)


@pytest.mark.django_db
def test_model_row_has_the_values_of_its_element_row(version):
    StatusFactory(codename="develop")
    add_model(
        version,
        "m-1",
        "datasets/x/Person",
        title="Asmuo",
        description="Aprašymas",
        level_given=3,
        status="develop",
        visibility="package",
        eli="https://a.example/law",
        uri="",
    )
    add_property(version, "p-1", "m-1", "id", access="public")

    row = model_row(version, "m-1")

    assert row.name == "Person"
    assert row.full_name == "datasets/x/Person"
    assert row.title == "Asmuo"
    assert row.description == "Aprašymas"
    assert row.level_given == 3
    assert row.status_codename == "develop"
    assert row.status_name
    assert row.visibility == 2  # the `Metadata` scale: package
    assert row.access == 2  # the highest access of its properties: public
    assert row.access_display == "public"
    assert row.eli == "https://a.example/law"
    assert not Metadata.objects.filter(content_type=ContentType.objects.get_for_model(ModelElement)).exists()


@pytest.mark.django_db
def test_model_row_visibility_and_access_are_none_without_a_value(version):
    add_model(version, "m-1", "x/Person")

    row = model_row(version, "m-1")

    assert row.visibility is None
    assert row.access is None
    assert row.access_display == ""


@pytest.mark.django_db
def test_model_row_level_is_the_implied_level_when_not_given(version):
    add_model(version, "m-1", "x/Person", implied={"level": 4})

    row = model_row(version, "m-1")

    assert row.level_given is None
    assert row.level_implied == 4


@pytest.mark.django_db
def test_model_row_base_is_the_base_model_of_the_version(version):
    add_model(version, "m-1", "x/Person")
    add_model(version, "m-2", "x/Child")
    base = BaseElement.objects.create(uuid="b-1", name="x/Person", model_uuid="m-2")
    add_element(version, base, "b-1", parent_uuid="m-2")

    row = model_row(version, "m-2")

    assert row.base_name == "Person"
    assert row.base_url == reverse(
        "model-structure", kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Person"}
    )
    assert model_row(version, "m-1").base_name is None


@pytest.mark.django_db
def test_model_row_is_changed_when_its_element_row_has_a_kind(version):
    add_model(version, "m-1", "x/Person", kind="MINOR")
    add_model(version, "m-2", "x/City")

    assert model_row(version, "m-1").changed is True
    assert model_row(version, "m-2").changed is False


@pytest.mark.django_db
def test_model_row_uri_link_resolves_the_prefix_of_the_version(version):
    prefix = PrefixElement.objects.create(uuid="p-1", name="dct", uri="http://purl.org/dc/terms/")
    add_element(version, prefix, "p-1")
    add_model(version, "m-1", "x/Person", uri="dct:Person")

    assert model_row(version, "m-1").uri_link == "http://purl.org/dc/terms/Person"


@pytest.mark.django_db
def test_model_rows_are_the_current_models_of_the_version_by_full_name(version):
    add_model(version, "m-2", "x/Zebra")
    add_model(version, "m-1", "x/Apple")
    other = VersionFactory(dataset=version.dataset, draft=False, status=VersionStatus.STABLE, version=2)
    add_model(other, "m-3", "x/Other")

    assert [row.full_name for row in model_rows(version)] == ["x/Apple", "x/Zebra"]


@pytest.mark.django_db
def test_model_row_urls_point_at_the_version_it_is_read_from(version):
    add_model(version, "m-1", "x/Person")

    row = model_row(version, "m-1")

    assert row.get_absolute_url() == reverse(
        "model-structure", kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Person"}
    )
    assert row.get_data_url() == reverse(
        "model-data", kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Person"}
    )
    assert row.get_api_url() == reverse(
        "getall-api", kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Person"}
    )


def mirror_legacy_structure(version) -> None:
    """The element rows of the legacy models and properties of `version`, with the same uuid (the views read the element rows)."""
    for metadata in Metadata.objects.filter(
        metadata_version=version, content_type=ContentType.objects.get_for_model(Model)
    ):
        add_model(version, str(metadata.uuid), metadata.name, uri=metadata.uri)
    for metadata in Metadata.objects.filter(
        metadata_version=version, content_type=ContentType.objects.get_for_model(Property)
    ):
        model_metadata = metadata_of(metadata.object.model).first()
        add_property(version, str(metadata.uuid), str(model_metadata.uuid), metadata.name, type=metadata.type)


@pytest.mark.django_db
def test_model_row_shows_no_value_and_no_mark_for_an_implied_title_with_no_text(version):
    add_model(version, "m-1", "x/Person", implied={"title": {"en": None, "lt": None}})

    shown = model_row(version, "m-1").shown_title

    assert shown.value is None
    assert shown.mark is None


@pytest.mark.django_db
def test_property_row_shows_no_value_and_no_mark_for_an_implied_description_with_no_text(version):
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "id")
    VersionElement.objects.filter(uuid="p-1").update(implied={"description": {"en": None, "lt": None}})

    shown = property_row(version, "m-1", "Person", "id").shown_description

    assert shown.value is None
    assert shown.mark is None


@pytest.mark.django_db
def test_model_row_shows_no_value_and_no_mark_for_an_implied_uri_with_no_concept(version):
    add_model(version, "m-1", "x/Person", implied={"uri": {"object": "http://x.example/P", "concept": None}})

    shown = model_row(version, "m-1").shown_uri

    assert shown.value is None
    assert shown.mark is None


@pytest.mark.django_db
def test_model_row_shows_an_implied_translation_with_text_as_derived(version):
    add_model(version, "m-1", "x/Person", implied={"title": {"en": None, "lt": "Asmuo"}})

    shown = model_row(version, "m-1").shown_title

    assert shown.value == "Asmuo"
    assert shown.mark == "derived"
