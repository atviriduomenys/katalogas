import json
from unittest.mock import Mock, patch

import pytest

from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.urls import reverse
from django_webtest import DjangoTestApp

from vitrina.api_example.models import ApiExample
from vitrina.datasets.factories import DatasetFactory
from vitrina.structure.factories import BaseFactory, MetadataFactory, ModelFactory, PropertyFactory, VersionFactory
from vitrina.structure.models import Metadata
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


def _add_model(dataset, version, name: str):
    model = ModelFactory(dataset=dataset, metadata_version=version)
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name=name,
        metadata_version=version,
    )
    return model


def _add_prop(model, name: str, dtype: str, **metadata):
    prop = PropertyFactory(model=model, metadata_version=model.metadata_version)
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=model.dataset,
        name=name,
        type=dtype,
        metadata_version=model.metadata_version,
        **metadata,
    )
    return prop


def _dataset_with_city_model():
    dataset = DatasetFactory()
    # DatasetFactory already adds a version; a newer one becomes the latest structure version.
    version = VersionFactory(dataset=dataset, version=dataset.latest_version().version + 1)
    model = _add_model(dataset, version, CITY)
    _add_prop(model, "name", "string")
    _add_prop(model, "population", "integer")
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


def _add_examples(dataset, content: str = EXAMPLES):
    example = ApiExample(dataset=dataset)
    example.yaml_file.save("example.yaml", ContentFile(content.encode("utf-8")), save=False)
    example.save()


def _spinta_answer(*answers: dict):
    """Spinta answers the requests in turn; the last answer repeats."""
    responses = [Mock(content=json.dumps(data)) for data in answers]
    return patch(
        "vitrina.structure.services.requests.get",
        side_effect=lambda *args, **kwargs: responses.pop(0) if len(responses) > 1 else responses[0],
    )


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


@pytest.mark.django_db
def test_getone_keeps_spinta_answer_without_id(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_examples(dataset)
    uuid = "7c1e3b52-5b7a-4c7e-9a61-2f0b6d2e8e10"

    with _spinta_answer({"name": "Klaipėda"}):
        resp = app.get(reverse("getone-api", args=[dataset.pk, version.pk, model.name, uuid]) + "?select(name)")

    assert resp.context["is_example_data"] is False
    assert "Klaipėda" in resp.context["response"]
    assert "Kaunas" not in resp.context["response"]


@pytest.mark.django_db
def test_getall_keeps_spinta_error(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_examples(dataset)

    with _spinta_answer({"errors": ["Nepavyko gauti duomenų iš Saugyklos per nustatytą laiką"]}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, model.name]))

    assert resp.context["is_example_data"] is False
    assert "Vilnius" not in resp.context["response"]


@pytest.mark.django_db
def test_getall_shows_examples_when_spinta_has_no_such_model(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_examples(dataset)

    with _spinta_answer({"errors": [{"code": "ModelNotFound"}]}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, model.name]))

    assert resp.context["is_example_data"] is True
    assert "Vilnius" in resp.context["response"]


@pytest.mark.django_db
def test_getall_with_filter_keeps_empty_answer_when_model_has_data(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_examples(dataset)

    with _spinta_answer({"_data": []}, {"_data": [{"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886"}]}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, model.name]) + "?name='Utena'")

    assert resp.context["is_example_data"] is False
    assert "Vilnius" not in resp.context["response"]


@pytest.mark.django_db
def test_getall_with_filter_shows_examples_when_model_has_no_data(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_examples(dataset)

    with _spinta_answer({"_data": []}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, model.name]) + "?name='Utena'")

    assert resp.context["is_example_data"] is True
    assert "Vilnius" in resp.context["response"]


@pytest.mark.django_db
def test_getall_examples_hide_properties_user_cannot_see(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_prop(model, "mayor", "string", access=Metadata.PRIVATE)
    _add_examples(dataset, EXAMPLES.replace("population: 588000", "population: 588000\nmayor: Slaptas"))

    with _spinta_answer({"_data": []}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, model.name]))

    assert resp.context["is_example_data"] is True
    assert "Vilnius" in resp.context["response"]
    assert "Slaptas" not in resp.context["response"]


@pytest.mark.django_db
def test_upload_and_show_inherited_property(app: DjangoTestApp, settings):
    settings.IS_DEV_FEATURES_ENABLED = True
    dataset, version, model = _dataset_with_city_model()
    base_model = _add_model(dataset, version, "datasets/gov/example/Place")
    _add_prop(base_model, "code", "string")
    model.base = BaseFactory(model=base_model)
    model.save()
    app.set_user(UserFactory(is_staff=True))

    resp = _upload(app, dataset, EXAMPLES.replace("name: Vilnius", "name: Vilnius\ncode: VNO"))
    assert "Naujas pavyzdinis failas sėkmingai pridėtas." in resp.text

    with _spinta_answer({"_data": []}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, model.name]))

    assert "VNO" in resp.context["response"]


@pytest.mark.django_db
def test_getone_keeps_not_found_when_model_has_data(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_examples(dataset)
    uuid = "7c1e3b52-5b7a-4c7e-9a61-2f0b6d2e8e10"

    with _spinta_answer(
        {"errors": [{"code": "ItemDoesNotExist"}]},
        {"_data": [{"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886"}]},
    ):
        resp = app.get(reverse("getone-api", args=[dataset.pk, version.pk, model.name, uuid]))

    assert resp.context["is_example_data"] is False
    assert "Kaunas" not in resp.context["response"]


@pytest.mark.django_db
def test_getall_with_example_id_not_fit_for_url(app: DjangoTestApp):
    dataset, version, model = _dataset_with_city_model()
    _add_examples(dataset, EXAMPLES.replace("_id: 0af24a60-00a2-4eab-aeff-bba86204bc98", "_id: a/b"))

    with _spinta_answer({"_data": []}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, model.name]))

    assert resp.context["is_example_data"] is True
    assert "Vilnius" in resp.context["response"]
    assert resp.context["actions"]["getone"].endswith("/None/")


@pytest.mark.django_db
def test_getall_of_older_structure_version_shows_no_examples(app: DjangoTestApp):
    dataset, version, _ = _dataset_with_city_model()
    old_version = dataset.dataset_version.exclude(pk=version.pk).get()
    old_model = _add_model(dataset, old_version, CITY)
    _add_prop(old_model, "name", "string")
    _add_examples(dataset)

    with _spinta_answer({"_data": []}):
        resp = app.get(reverse("getall-api", args=[dataset.pk, old_version.pk, old_model.name]))

    assert resp.context["is_example_data"] is False
    assert "Vilnius" not in resp.context["response"]
