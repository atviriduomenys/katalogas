"""Bug 06: the legacy edit page of an APROF opens and saves its title and description."""

import pytest
from django.urls import reverse

from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.orgs.factories import OrganizationFactory
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db


def _aprof() -> Dataset:
    organization = OrganizationFactory()
    return DatasetFactory(
        subclass=DCATResourceSubclass.objects.get(name=DCATResourceSubclass.APROF),
        organization=organization,
        is_public=False,
        metadata=f"{organization.name}/locn",
    )


def test_update_page_of_an_aprof_opens(client):
    dataset = _aprof()
    client.force_login(UserFactory(is_superuser=True))

    response = client.get(reverse("dataset-change", kwargs={"pk": dataset.pk}))

    assert response.status_code == 200


def test_detail_page_of_an_aprof_opens(client):
    dataset = _aprof()
    client.force_login(UserFactory(is_superuser=True))

    response = client.get(reverse("dataset-detail", kwargs={"pk": dataset.pk}), follow=True)

    assert response.status_code == 200


def test_update_of_an_aprof_saves_the_title(client):
    dataset = _aprof()
    name = dataset.name
    client.force_login(UserFactory(is_superuser=True))

    response = client.post(
        reverse("dataset-change", kwargs={"pk": dataset.pk}),
        {
            "title": "Naujas pavadinimas",
            "title_lt": "Naujas pavadinimas",
            "description": "Aprašymas",
            "description_lt": "Aprašymas",
        },
    )

    dataset.refresh_from_db()
    assert response.status_code == 302
    assert dataset.title == "Naujas pavadinimas"
    assert dataset.name == name
