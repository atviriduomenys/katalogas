"""The legacy `Model` and `Property` rows are found by their element uuid, and the import and the UI write no `Metadata`
row for them (spec 6.9, decided D-065 and D-066, task 35-1-16)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.structure.models import Metadata, Model, Property
from vitrina.users.factories import UserFactory


def _legacy_metadata(dataset, content_type: type, name: str) -> Metadata:
    return Metadata.objects.get(
        dataset=dataset, content_type=ContentType.objects.get_for_model(content_type), name=name
    )


def _kinds(dataset=None) -> list:
    """The content types of the two kinds 35-1-16 stops writing; with a dataset, its `Metadata` rows of those kinds, as values."""
    kinds = [ContentType.objects.get_for_model(Model), ContentType.objects.get_for_model(Property)]
    if dataset is None:
        return kinds
    return list(Metadata.objects.filter(dataset=dataset, content_type__in=kinds).order_by("pk").values())


def _legacy_pks(version) -> tuple[list[int], list[int]]:
    return (
        list(Model.objects.filter(metadata_version=version).order_by("pk").values_list("pk", flat=True)),
        list(Property.objects.filter(metadata_version=version).order_by("pk").values_list("pk", flat=True)),
    )


@pytest.mark.django_db
def test_backfill_gives_a_legacy_model_and_property_the_uuid_of_its_metadata_row():
    backfill = importlib.import_module("vitrina.structure.migrations.0057_model_property_element_uuid_backfill")
    slug = _name("legacy-key-backfill")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=[*_model("Person"), {"property": "code", "type": "string"}]))
    # The state before the stop: the legacy rows have their own `Metadata` rows and no key yet.
    person = Model.objects.get(metadata_version=version)
    code = Property.objects.filter(metadata_version=version).order_by("pk").last()  # `code`, after the key `id`
    Metadata.objects.filter(metadata_version=version, content_type__in=_kinds()).delete()
    Metadata.objects.create(
        dataset=dataset,
        uuid="person-uuid",
        name=f"{slug}/Person",
        content_type=ContentType.objects.get_for_model(Model),
        object_id=person.pk,
        metadata_version=version,
        version=1,
    )
    Metadata.objects.create(
        dataset=dataset,
        uuid="code-uuid",
        name="code",
        content_type=ContentType.objects.get_for_model(Property),
        object_id=code.pk,
        metadata_version=version,
        version=1,
    )
    Model.objects.filter(pk=person.pk).update(element_uuid="")
    Property.objects.filter(pk=code.pk).update(element_uuid="")

    backfill.backfill_element_uuid(django_apps, None)

    assert Model.objects.get(pk=person.pk).element_uuid == "person-uuid"
    assert Property.objects.get(pk=code.pk).element_uuid == "code-uuid"


@pytest.mark.django_db
def test_backfill_leaves_the_key_empty_for_a_legacy_row_with_no_metadata_row():
    backfill = importlib.import_module("vitrina.structure.migrations.0057_model_property_element_uuid_backfill")
    slug = _name("legacy-key-orphan")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Person")))
    orphan = Model.objects.create(dataset=dataset, metadata_version=version)

    backfill.backfill_element_uuid(django_apps, None)

    assert Model.objects.get(pk=orphan.pk).element_uuid == ""


@pytest.mark.django_db
def test_a_re_import_keeps_the_legacy_pks_and_writes_no_metadata_row_for_a_model_or_a_property():
    slug = _name("legacy-key-reimport")
    dataset = _dataset(slug)
    text = _csv(slug, rows=[*_model("Person", title="Asmuo"), {"property": "code", "type": "string"}])
    version = _import(dataset, text)
    pks = _legacy_pks(version)
    kinds = _kinds(dataset)

    _import(dataset, text.replace("Asmuo", "Žmogus"), version)

    assert _legacy_pks(version) == pks
    assert _kinds(dataset) == kinds


@pytest.mark.django_db
def test_a_model_created_in_the_ui_is_found_by_the_next_import_and_the_next_edit(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("legacy-key-ui")
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=_model("Person")))
    person_pk = Model.objects.get(metadata_version=version).pk

    form = app.get(reverse("model-create", args=[dataset.pk, version.pk])).forms["model-form"]
    form["name"] = "Place"
    form["title"] = "Vieta"
    form.submit()
    place_pk = Model.objects.filter(metadata_version=version).exclude(pk=person_pk).get().pk

    _import(dataset, _csv(slug, rows=[*_model("Person"), *_model("Place", title="Vieta")]), version)
    assert Model.objects.filter(metadata_version=version).exclude(pk=person_pk).get().pk == place_pk

    form = app.get(reverse("model-update", args=[dataset.pk, version.pk, "Place"])).forms["model-form"]
    form["is_parameterized"] = True
    form.submit()
    assert Model.objects.get(pk=place_pk).is_parameterized is True


@pytest.mark.django_db
def test_a_model_and_a_property_edited_in_the_ui_write_no_metadata_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("legacy-key-ui-edit")
    dataset = _dataset(slug)
    version = _import(
        dataset, _csv(slug, rows=[*_model("Person", title="Asmuo"), {"property": "code", "type": "string"}])
    )
    kinds = _kinds(dataset)

    form = app.get(reverse("model-update", args=[dataset.pk, version.pk, "Person"])).forms["model-form"]
    form["title"] = "Žmogus"
    form.submit()
    form = app.get(reverse("property-update", args=[dataset.pk, version.pk, "Person", "code"])).forms["property-form"]
    form["title"] = "Kodas"
    form.submit()

    assert _kinds(dataset) == kinds
