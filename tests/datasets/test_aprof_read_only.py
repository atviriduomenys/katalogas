"""APROF resources are read-only, except re-import and translation of title and description (semantic-layer-aprof 4.1)."""

import pytest
from django.urls import reverse
from django_webtest import DjangoTestApp

from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.orgs.factories import OrganizationFactory
from vitrina.structure.factories import VersionFactory
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db


def _aprof(**kwargs) -> Dataset:
    kwargs.setdefault("organization", OrganizationFactory())
    kwargs.setdefault("is_public", False)
    kwargs.setdefault("metadata", f"{kwargs['organization'].name}/locn")
    return DatasetFactory(subclass=DCATResourceSubclass.objects.get(name=DCATResourceSubclass.APROF), **kwargs)


def test_legacy_edit_form_of_an_aprof_offers_only_the_title_and_description(app: DjangoTestApp):
    dataset = _aprof()
    app.set_user(UserFactory(is_superuser=True))

    form = app.get(reverse("dataset-change", kwargs={"pk": dataset.pk})).forms["dataset-form"]

    assert "title" in form.fields
    assert "description" in form.fields
    assert "name" not in form.fields
    assert "category" not in form.fields


def test_legacy_edit_of_an_aprof_saves_the_title_and_keeps_the_name(app: DjangoTestApp):
    dataset = _aprof()
    name = dataset.name
    app.set_user(UserFactory(is_superuser=True))

    form = app.get(reverse("dataset-change", kwargs={"pk": dataset.pk})).forms["dataset-form"]
    form["title"] = "Naujas pavadinimas"
    response = form.submit()

    dataset.refresh_from_db()
    assert response.status_code == 302
    assert dataset.title == "Naujas pavadinimas"
    assert dataset.name == name


def test_structure_model_create_is_refused_for_an_aprof(app: DjangoTestApp):
    dataset = _aprof()
    app.set_user(UserFactory(is_superuser=True))

    response = app.get(reverse("model-create-no-version", args=[dataset.pk]), expect_errors=True)

    assert response.status_code == 403


def test_structure_model_create_is_allowed_for_a_dataset(app: DjangoTestApp):
    dataset = DatasetFactory(organization=OrganizationFactory(), is_public=False)
    app.set_user(UserFactory(is_superuser=True))

    response = app.get(reverse("model-create-no-version", args=[dataset.pk]))

    assert response.status_code == 200


def test_structure_import_form_is_available_for_an_aprof(app: DjangoTestApp):
    dataset = _aprof()
    version = VersionFactory(dataset=dataset)
    app.set_user(UserFactory(is_superuser=True))

    response = app.get(reverse("dataset-structure-import", args=[dataset.pk, version.pk]))

    assert response.status_code == 200
    assert "dataset-structure-form" in response.forms


@pytest.mark.parametrize(
    "url_name",
    ["dataset-change", "model-create-no-version", "dataset-structure-import-no-version"],
)
def test_user_without_rights_cannot_open_an_aprof_edit_page(app: DjangoTestApp, url_name: str):
    dataset = _aprof()
    app.set_user(UserFactory())

    response = app.get(reverse(url_name, args=[dataset.pk]), expect_errors=True)

    assert response.status_code == 403
