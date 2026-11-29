import json
from unittest.mock import Mock, patch

import pytest

from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.urls import reverse
from django_webtest import DjangoTestApp

from vitrina.api_example.models import ApiExample
from vitrina.datasets.factories import DatasetFactory
from vitrina.structure.factories import MetadataFactory, ModelFactory, PropertyFactory, VersionFactory
from vitrina.users.factories import UserFactory

CITY = "datasets/gov/example/City"
EXAMPLES = """\
---
_type: datasets/gov/example/City
_id: 0af24a60-00a2-4eab-aeff-bba86204bc98
name: Vilnius
population: 588000
---
_type: datasets/gov/example/City
_id: 7c1e3b52-5b7a-4c7e-9a61-2f0b6d2e8e10
name: Kaunas
population: 305000
"""


def _dataset_with_city_model():
    dataset = DatasetFactory()
    # DatasetFactory already adds a version; a newer one becomes the latest structure version.
    version = VersionFactory(dataset=dataset, version=dataset.latest_version().version + 1)
    model = ModelFactory(dataset=dataset, metadata_version=version)
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name=CITY,
        metadata_version=version,
    )
    for name, dtype in [("name", "string"), ("population", "integer")]:
        prop = PropertyFactory(model=model, metadata_version=version)
        MetadataFactory(
            content_type=ContentType.objects.get_for_model(prop),
            object_id=prop.pk,
            dataset=dataset,
            name=name,
            type=dtype,
            metadata_version=version,
        )
    return dataset, version, model


def _upload(app: DjangoTestApp, dataset, content: str):
    form = app.get(reverse("file_upload", args=[dataset.pk])).forms["file_upload_form"]
    form["code_field"] = content
    return form.submit()


@pytest.mark.django_db
def test_api_example_yaml_file_import_without_permission(app: DjangoTestApp):
    user = UserFactory()
    dataset = DatasetFactory()

    app.set_user(user)
    url = reverse("file_upload", args=[dataset.pk])
    resp = app.get(url, expect_errors=True)

    assert resp.status_code == 403


@pytest.mark.django_db
def test_upload_redirects_to_structure_when_dev_features_disabled(app: DjangoTestApp, settings):
    settings.IS_DEV_FEATURES_ENABLED = False
    dataset, _, _ = _dataset_with_city_model()
    app.set_user(UserFactory(is_staff=True))

    resp = app.get(reverse("file_upload", args=[dataset.pk]))

    assert resp.status_code == 302
    assert resp.location == reverse("dataset-structure-no-version", args=[dataset.pk])


@pytest.mark.django_db
def test_upload_valid_examples(app: DjangoTestApp, settings):
    settings.IS_DEV_FEATURES_ENABLED = True
    dataset, _, _ = _dataset_with_city_model()
    app.set_user(UserFactory(is_staff=True))

    resp = _upload(app, dataset, EXAMPLES)

    assert "Naujas pavyzdinis failas sėkmingai pridėtas." in resp.text
    assert ApiExample.objects.filter(dataset=dataset).exists()


@pytest.mark.django_db
def test_upload_examples_not_matching_structure(app: DjangoTestApp, settings):
    settings.IS_DEV_FEATURES_ENABLED = True
    dataset, _, _ = _dataset_with_city_model()
    app.set_user(UserFactory(is_staff=True))

    resp = _upload(
        app,
        dataset,
        f"---\n_type: {CITY}\npavadinimas: Vilnius\npopulation: daug\n---\n_type: datasets/gov/example/Kitas\n",
    )

    assert f"1 įrašas ({CITY}): savybė pavadinimas nerasta modelyje." in resp.text
    assert f"1 įrašas ({CITY}): savybės population reikšmė &#x27;daug&#x27; neatitinka tipo integer." in resp.text
    assert "2 įrašas: modelis datasets/gov/example/Kitas nerastas duomenų rinkinio struktūroje." in resp.text
    assert not ApiExample.objects.filter(dataset=dataset).exists()


@pytest.mark.django_db
def test_upload_invalid_yaml(app: DjangoTestApp, settings):
    settings.IS_DEV_FEATURES_ENABLED = True
    dataset, _, _ = _dataset_with_city_model()
    app.set_user(UserFactory(is_staff=True))

    resp = _upload(app, dataset, "name: [Vilnius")

    assert "Neteisingas YAML failas." in resp.text
    assert not ApiExample.objects.filter(dataset=dataset).exists()


@pytest.mark.django_db
def test_upload_examples_without_structure(app: DjangoTestApp, settings):
    settings.IS_DEV_FEATURES_ENABLED = True
    dataset = DatasetFactory()
    app.set_user(UserFactory(is_staff=True))

    resp = _upload(app, dataset, EXAMPLES)

    assert "Duomenų rinkinys neturi struktūros" in resp.text
    assert not ApiExample.objects.filter(dataset=dataset).exists()


def _add_examples(dataset):
    example = ApiExample(dataset=dataset)
    example.yaml_file.save("example.yaml", ContentFile(EXAMPLES.encode("utf-8")), save=False)
    example.save()


def _spinta_answer(data: dict):
    return patch("vitrina.structure.services.requests.get", return_value=Mock(content=json.dumps(data)))


@pytest.mark.django_db
def test_getall_shows_examples_when_spinta_has_no_data(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_examples(dataset)

    with _spinta_answer({"_data": []}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, model.name]))

    assert resp.context["is_example_data"] is True
    assert "Vilnius" in resp.context["response"]
    assert "Kaunas" not in resp.context["response"]
    assert resp.html.find(id="example-data-notice")
    assert "0af24a60-00a2-4eab-aeff-bba86204bc98" in resp.context["actions"]["getone"]


@pytest.mark.django_db
def test_getall_shows_spinta_data_when_there_is_some(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_examples(dataset)

    with _spinta_answer({"_data": [{"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "name": "Klaipėda"}]}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, model.name]))

    assert resp.context["is_example_data"] is False
    assert "Klaipėda" in resp.context["response"]
    assert "Vilnius" not in resp.context["response"]
    assert not resp.html.find(id="example-data-notice")


@pytest.mark.django_db
def test_getall_without_examples_keeps_spinta_answer(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()

    with _spinta_answer({"_data": []}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, model.name]))

    assert resp.context["is_example_data"] is False
    assert not resp.html.find(id="example-data-notice")


@pytest.mark.django_db
def test_getone_shows_example_when_spinta_has_no_data(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_examples(dataset)
    uuid = "7c1e3b52-5b7a-4c7e-9a61-2f0b6d2e8e10"

    with _spinta_answer({"errors": [{"code": "ItemDoesNotExist"}]}):
        resp = app.get(reverse("getone-api", args=[dataset.pk, version.pk, model.name, uuid]))

    assert resp.context["is_example_data"] is True
    assert "Kaunas" in resp.context["response"]
    assert "Vilnius" not in resp.context["response"]
