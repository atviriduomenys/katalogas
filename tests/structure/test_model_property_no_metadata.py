"""A model and a property are written without a `Metadata` row (spec 6.2, 6.8 Phase 3, task 35-1-16)."""

from __future__ import annotations

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.datasets.models import Dataset
from vitrina.structure.models import Metadata, Model, ModelElement, Property, PropertyElement, Version, VersionElement
from vitrina.users.factories import UserFactory


def _legacy_rows(dataset: Dataset):
    """The `Metadata` rows of the dataset whose content is a model or a property, the kinds 35-1-16 stops writing."""
    kinds = [ContentType.objects.get_for_model(Model), ContentType.objects.get_for_model(Property)]
    return Metadata.objects.filter(dataset=dataset, content_type__in=kinds)


def _rows(version: Version, element_type: type) -> dict[str, VersionElement]:
    """The current element rows of `version` of one kind, by element name."""
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(element_type), current_id__isnull=False
    )
    return {row.current.name: row for row in rows}


@pytest.mark.django_db
def test_import_writes_no_metadata_row_for_a_model_or_a_property():
    slug = _name("model-property-import")
    dataset = _dataset(slug)
    rows = [
        *_model("Person", title="Asmuo", level="3", status="completed", visibility="public", eli="https://a.example/x"),
        {"property": "code", "type": "string", "title": "Kodas", "level": "4", "source": "CODE", "access": "public"},
        {"property": "contact.name", "type": "string"},
    ]
    version = _import(dataset, _csv(slug, rows=rows))

    assert not _legacy_rows(dataset).exists()
    [person] = [row for name, row in _rows(version, ModelElement).items() if name.endswith("/Person")]
    assert person.current.level_given == 3
    assert person.current.status
    assert person.current.safe_translation_getter("title", any_language=True) == "Asmuo"
    code = _rows(version, PropertyElement)["code"]
    assert code.current.model_uuid == person.uuid
    assert code.current.type == "string"
    assert code.current.level_given == 4
    assert code.current.source == "CODE"
    assert code.current.access == "public"
    assert code.current.safe_translation_getter("title", any_language=True) == "Kodas"


@pytest.mark.django_db
def test_a_second_import_writes_no_metadata_row_for_a_model_or_a_property():
    slug = _name("model-property-reimport")
    dataset = _dataset(slug)
    text = _csv(slug, rows=[*_model("Person"), {"property": "code", "type": "string"}])
    version = _import(dataset, text)
    _import(dataset, text, version)

    assert not _legacy_rows(dataset).exists()
    assert set(_rows(version, PropertyElement)) == {"id", "code"}


@pytest.mark.django_db
def test_model_create_in_the_ui_writes_no_metadata_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-model-no-metadata")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Person")))

    form = app.get(reverse("model-create", args=[dataset.pk, version.pk])).forms["model-form"]
    form["name"] = "Place"
    form["title"] = "Vieta"
    form["level"] = 3
    form.submit()

    assert not _legacy_rows(dataset).exists()
    place = _rows(version, ModelElement)[f"{slug}/Place"].current
    assert place.level_given == 3
    assert place.safe_translation_getter("title", any_language=True) == "Vieta"


@pytest.mark.django_db
def test_property_create_in_the_ui_writes_no_metadata_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-prop-no-metadata")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Person", title="Asmuo")))

    form = app.get(reverse("property-create", args=[dataset.pk, version.pk, "Person"])).forms["property-form"]
    form["name"] = "code"
    form["type"] = "string"
    form["title"] = "Kodas"
    form["level"] = 3
    form["access"] = Metadata.OPEN
    form["visibility"] = Metadata.VISIBILITY_PUBLIC
    form.submit()

    assert not _legacy_rows(dataset).exists()
    code = _rows(version, PropertyElement)["code"].current
    assert code.level_given == 3
    assert code.safe_translation_getter("title", any_language=True) == "Kodas"
