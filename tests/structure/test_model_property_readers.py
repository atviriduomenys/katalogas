"""The names, titles, levels, links and choices of a legacy model and property are read from the element rows of their
version, found by the key `(metadata_version, element_uuid)` (spec 6.9, decided D-065; task 35-1-16a).
"""

from __future__ import annotations

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from tests.structure.helpers import restore_legacy_metadata
from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.structure.services import create_draft
from vitrina.structure.element_reads import model_elements, version_property_elements
from vitrina.datasets.models import Dataset
from vitrina.structure import AccessType
from vitrina.structure.forms import BaseWidget, PropertyRefWidget, RefWidget
from vitrina.structure.models import Metadata, Model, ModelElement, Property, PropertyElement, Version, VersionElement


def _keyed_without_metadata(version: Version) -> None:
    """Keys the legacy rows of `version` by their element uuid, as D-065 does, and drops their `Metadata` rows.

    The uuid of a legacy row's `Metadata` row is the uuid of its element row (the import gives both the same uuid).
    """
    for meta in Metadata.objects.filter(metadata_version=version, content_type__in=_kinds()):
        if meta.content_type_id == ContentType.objects.get_for_model(Model).pk:
            Model.objects.filter(pk=meta.object_id).update(element_uuid=meta.uuid)
        else:
            Property.objects.filter(pk=meta.object_id).update(element_uuid=meta.uuid)
    Metadata.objects.filter(metadata_version=version, content_type__in=_kinds()).delete()


def _kinds() -> list[ContentType]:
    return [ContentType.objects.get_for_model(Model), ContentType.objects.get_for_model(Property)]


def _person(version: Version) -> Model:
    """The model of a one-model fixture, the first one written."""
    return Model.objects.filter(metadata_version=version).order_by("pk").first()


def _prop(version: Version, name: str) -> Property:
    return Property.objects.get(metadata_version=version, element_uuid=_element(version, PropertyElement, name).uuid)


def _element(version: Version, element_type: type, name: str) -> VersionElement:
    return VersionElement.objects.get(
        version=version,
        element_type=ContentType.objects.get_for_model(element_type),
        current_id__isnull=False,
        name=name,
    )


def _without_key(dataset: Dataset, version: Version, content_type: type, obj_pk: int, name: str) -> None:
    """A legacy row with its `Metadata` row and no key: the row the import writes before the key exists (the old state)."""
    Metadata.objects.create(
        dataset=dataset,
        uuid="legacy-no-key",
        name=name,
        title="Titulas",
        content_type=ContentType.objects.get_for_model(content_type),
        object_id=obj_pk,
        metadata_version=version,
        version=1,
    )


@pytest.mark.django_db
def test_model_accessors_read_the_element_rows_without_a_metadata_row():
    slug = _name("model-readers")
    dataset = _dataset(slug)
    version = _import(
        dataset, _csv(slug, rows=_model("Person", title="Asmuo", description="Aprašymas", visibility="public"))
    )
    _keyed_without_metadata(version)
    person = _person(version)

    assert person.name == "Person"
    assert person.full_name == f"{slug}/Person"
    assert person.title == "Asmuo"
    assert person.description == "Aprašymas"
    assert person.visibility == Metadata.VISIBILITY_PUBLIC
    assert str(person) == f"{slug}/Person"
    kwargs = {"pk": dataset.pk, "model": "Person", "version_id": version.pk}
    assert person.get_absolute_url() == reverse("model-structure", kwargs=kwargs)
    assert person.get_data_url() == reverse("model-data", kwargs=kwargs)
    assert person.get_api_url() == reverse(
        "getall-api", kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "Person"}
    )


@pytest.mark.django_db
def test_model_accessors_give_the_values_of_the_metadata_row_they_replace():
    slug = _name("model-readers-same")
    dataset = _dataset(slug)
    version = _import(
        dataset, _csv(slug, rows=_model("Person", title="Asmuo", description="Aprašymas", visibility="package"))
    )
    restore_legacy_metadata(version)  # the row the import wrote before the stop (35-1-16)
    person = _person(version)
    meta = Metadata.objects.get(content_type=ContentType.objects.get_for_model(Model), metadata_version=version)
    Model.objects.filter(pk=person.pk).update(element_uuid=meta.uuid)
    person = Model.objects.get(pk=person.pk)

    assert (person.name, person.full_name) == (meta.name.split("/")[-1], meta.name)
    assert (person.title, person.description) == (meta.title, meta.description)
    assert person.visibility == meta.visibility
    assert person.get_absolute_url() == reverse(
        "model-structure", kwargs={"pk": dataset.pk, "model": "Person", "version_id": version.pk}
    )


@pytest.mark.django_db
def test_model_without_an_element_uuid_reads_empty_values_and_no_urls():
    slug = _name("model-readers-orphan")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Person")))
    orphan = Model.objects.create(dataset=dataset, metadata_version=version)
    _without_key(dataset, version, Model, orphan.pk, f"{slug}/Orphan")

    assert (orphan.name, orphan.full_name, orphan.title, orphan.description) == ("", "", "", "")
    assert orphan.visibility is None
    assert str(orphan) == ""
    assert (orphan.get_absolute_url(), orphan.get_data_url(), orphan.get_api_url()) == (None, None, None)


@pytest.mark.django_db
def test_model_access_display_reads_the_property_elements():
    slug = _name("model-readers-access")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(slug, rows=[*_model("Person"), {"property": "code", "type": "string", "access": "public"}]),
    )
    _keyed_without_metadata(version)

    assert _person(version).access_display_value == str(AccessType.PUBLIC.label)


@pytest.mark.django_db
def test_model_average_level_is_taken_from_the_element_rows():
    from vitrina.structure.element_reads import model_average_level  # not yet written: the test is red

    slug = _name("model-readers-level")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(slug, rows=[*_model("Person", level="2"), {"property": "code", "type": "string", "level": "4"}]),
    )
    _keyed_without_metadata(version)

    assert model_average_level(version, _element(version, ModelElement, f"{slug}/Person").uuid) == 3


@pytest.mark.django_db
def test_property_accessors_read_the_element_row_without_a_metadata_row():
    slug = _name("property-readers")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(
            slug,
            rows=[*_model("Person"), {"property": "code", "type": "string", "title": "Kodas", "visibility": "public"}],
        ),
    )
    _keyed_without_metadata(version)
    code = _prop(version, "code")

    assert code.name == "code"
    assert code.title == "Kodas"
    assert code.description == ""
    assert code.visibility == Metadata.VISIBILITY_PUBLIC
    assert str(code) == "code"
    assert code.get_absolute_url() == reverse(
        "property-structure",
        kwargs={"pk": dataset.pk, "model": "Person", "prop": "code", "version_id": version.pk},
    )


@pytest.mark.django_db
def test_property_without_an_element_uuid_reads_empty_values_and_no_url():
    slug = _name("property-readers-orphan")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Person")))
    person = _person(version)
    orphan = Property.objects.create(model=person, metadata_version=version, given=False)
    _without_key(dataset, version, Property, orphan.pk, "code")

    assert (orphan.name, orphan.title, orphan.description) == ("", "", "")
    assert orphan.visibility is None
    assert str(orphan) == ""
    assert orphan.get_absolute_url() is None


@pytest.mark.django_db
def test_choice_labels_and_searches_read_the_element_rows():
    slug = _name("choice-readers")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(slug, rows=[*_model("Person", title="Asmuo"), {"property": "code", "type": "string", "title": "Kodas"}]),
    )
    _keyed_without_metadata(version)
    person = model_elements(version).get(name__endswith="/Person")

    assert BaseWidget().label_from_instance(person) == "Person - Asmuo"
    assert PropertyRefWidget().label_from_instance(person) == "Person - Asmuo"
    assert list(BaseWidget().filter_queryset(None, "Asm", model_elements(version))) == [person]
    assert list(BaseWidget().filter_queryset(None, "Person", model_elements(version))) == [person]
    assert BaseWidget().result_from_instance(person, None)["id"] == person.uuid
    code = version_property_elements(version).get(name="code")
    assert list(RefWidget().filter_queryset(None, "cod", version_property_elements(version))) == [code]


def _release(version: Version) -> Version:
    Version.objects.filter(pk=version.pk).update(draft=False, major=1, minor=0, patch=0)
    version.refresh_from_db()
    return version


def _forget_level(dataset: Dataset) -> None:
    """The import already averaged the dataset: the test averages it again, from nothing."""
    Dataset.objects.filter(pk=dataset.pk).update(average_level=None)


def _stored_level(dataset: Dataset) -> int | None:
    return Dataset.objects.values_list("average_level", flat=True).get(pk=dataset.pk)


def _leveled(slug: str, level: str) -> list[dict]:
    return [*_model("Person", level=level), {"property": "code", "type": "string", "level": level}]


@pytest.mark.django_db
def test_dataset_level_averages_the_element_rows_of_the_current_version_only():
    slug = _name("dataset-level-current")
    dataset = _dataset(slug)
    released = _release(_import(dataset, _csv(slug, rows=_leveled(slug, "5"))))
    draft = create_draft(dataset)
    _import(dataset, _csv(slug, rows=_leveled(slug, "1")), draft)
    assert dataset.latest_version().pk == draft.pk != released.pk
    _forget_level(dataset)

    dataset.update_level()

    assert _stored_level(dataset) == 1


@pytest.mark.django_db
def test_dataset_level_reads_no_metadata_row_of_a_model_or_a_property():
    slug = _name("dataset-level-no-metadata")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_leveled(slug, "2")))
    _keyed_without_metadata(version)
    _forget_level(dataset)

    dataset.update_level()

    assert _stored_level(dataset) == 2


@pytest.mark.django_db
def test_dataset_level_without_a_version_writes_nothing():
    slug = _name("dataset-level-no-version")
    dataset = _dataset(slug)

    dataset.update_level()

    assert _stored_level(dataset) is None
