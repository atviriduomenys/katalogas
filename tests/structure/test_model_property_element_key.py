"""The legacy `Model` and `Property` rows carry the element key `element_uuid`: the uuid of their element row in their own
version (spec 6.2, decided D-065; task 35-1-16c)."""

from __future__ import annotations

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.structure.models import Metadata, Model, ModelElement, Property, PropertyElement, Version, VersionElement
from vitrina.users.factories import UserFactory


def _element_rows(version: Version, element_type: type) -> dict[str, VersionElement]:
    """The current element rows of `version` of one kind, by element name."""
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(element_type), current_id__isnull=False
    )
    return {row.current.name: row for row in rows}


def _model_name(slug: str, name: str) -> str:
    return f"{slug}/{name}"


@pytest.mark.django_db
def test_import_gives_a_model_and_a_property_the_key_of_their_element_row():
    slug = _name("element-key-import")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=[*_model("Person"), {"property": "code", "type": "string"}]))

    person_uuid = _element_rows(version, ModelElement)[_model_name(slug, "Person")].uuid
    code_uuid = _element_rows(version, PropertyElement)["code"].uuid

    assert Model.objects.get(metadata_version=version, element_uuid=person_uuid).element_uuid == person_uuid
    assert Property.objects.get(metadata_version=version, element_uuid=code_uuid).element_uuid == code_uuid


@pytest.mark.django_db
def test_every_model_and_property_of_an_import_is_found_once_by_its_key():
    slug = _name("element-key-every")
    dataset = _dataset(slug)
    rows = [
        *_model("Person"),
        {"property": "code", "type": "string"},
        {"property": "contact.name", "type": "string"},
        *_model("Place"),
        {"property": "id", "type": "integer"},
    ]
    version = _import(dataset, _csv(slug, rows=rows))

    for row in _element_rows(version, ModelElement).values():
        assert Model.objects.get(metadata_version=version, element_uuid=row.uuid)
    for row in _element_rows(version, PropertyElement).values():
        assert Property.objects.get(metadata_version=version, element_uuid=row.uuid)
    # The implicit parent of `contact.name` (D-024) has no element row, so it keeps the empty key.
    implicit = Property.objects.get(metadata_version=version, element_uuid="")
    contact_name = Property.objects.get(
        metadata_version=version, element_uuid=_element_rows(version, PropertyElement)["contact.name"].uuid
    )
    assert contact_name.property_id == implicit.pk


@pytest.mark.django_db
def test_a_re_import_keeps_the_legacy_pks_and_the_key():
    slug = _name("element-key-reimport")
    dataset = _dataset(slug)
    text = _csv(slug, rows=[*_model("Person", title="Asmuo"), {"property": "code", "type": "string"}])
    version = _import(dataset, text)
    person_uuid = _element_rows(version, ModelElement)[_model_name(slug, "Person")].uuid
    code_uuid = _element_rows(version, PropertyElement)["code"].uuid
    person_pk = Model.objects.get(metadata_version=version, element_uuid=person_uuid).pk
    code_pk = Property.objects.get(metadata_version=version, element_uuid=code_uuid).pk

    _import(dataset, text.replace("Asmuo", "Žmogus"), version)

    assert Model.objects.get(metadata_version=version, element_uuid=person_uuid).pk == person_pk
    assert Property.objects.get(metadata_version=version, element_uuid=code_uuid).pk == code_pk


@pytest.mark.django_db
def test_an_import_into_a_draft_with_a_keyless_legacy_row_is_refused():
    """A keyless model or given property row refuses the import, which writes nothing (spec 6.2, D-071)."""
    slug = _name("element-key-refused")
    dataset = _dataset(slug)
    text = _csv(slug, rows=[*_model("Person", title="Asmuo"), {"property": "code", "type": "string"}])
    version = _import(dataset, text)
    person_uuid = _element_rows(version, ModelElement)[_model_name(slug, "Person")].uuid
    code_uuid = _element_rows(version, PropertyElement)["code"].uuid
    Model.objects.filter(metadata_version=version, element_uuid=person_uuid).update(element_uuid="")
    Property.objects.filter(metadata_version=version, element_uuid=code_uuid).update(element_uuid="")
    before = (
        list(Model.objects.filter(metadata_version=version).values_list("pk", "element_uuid")),
        list(Property.objects.filter(metadata_version=version).values_list("pk", "element_uuid")),
    )

    with pytest.raises(ValidationError):
        _import(dataset, text.replace("Asmuo", "Žmogus"), version)

    after = (
        list(Model.objects.filter(metadata_version=version).values_list("pk", "element_uuid")),
        list(Property.objects.filter(metadata_version=version).values_list("pk", "element_uuid")),
    )
    assert after == before


@pytest.mark.django_db
def test_a_model_and_a_property_created_in_the_ui_get_the_key_of_their_element_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("element-key-ui")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Person", title="Asmuo")))
    person = Model.objects.get(metadata_version=version)

    form = app.get(reverse("model-create", args=[dataset.pk, version.pk])).forms["model-form"]
    form["name"] = "Place"
    form["title"] = "Vieta"
    form.submit()
    place_uuid = _element_rows(version, ModelElement)[_model_name(slug, "Place")].uuid
    place = Model.objects.get(metadata_version=version, element_uuid=place_uuid)
    assert place.pk != person.pk

    form = app.get(reverse("property-create", args=[dataset.pk, version.pk, "Place"])).forms["property-form"]
    form["name"] = "code"
    form["type"] = "string"
    form["title"] = "Kodas"
    form["level"] = 3
    form["access"] = Metadata.OPEN
    form["visibility"] = Metadata.VISIBILITY_PUBLIC
    form.submit()
    code_uuid = _element_rows(version, PropertyElement)["code"].uuid
    assert Property.objects.get(metadata_version=version, element_uuid=code_uuid).model == place
