import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from vitrina.api.factories import APIKeyFactory
from vitrina.api.models import ApiKey
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.orgs.factories import OrganizationFactory, RepresentativeFactory
from vitrina.orgs.models import Organization, Representative
from vitrina.orgs.services import hash_api_key
from vitrina.users.factories import UserFactory


@pytest.fixture(autouse=True)
def https(app: DjangoTestApp) -> None:
    app.extra_environ["wsgi.url_scheme"] = "https"


def assert_key_shown_once(app: DjangoTestApp, response, key_url: str, members_url: str) -> None:
    assert response.status_code == 302
    assert response.location.endswith(key_url)

    page = response.follow()
    assert "no-store" in page.headers["Cache-Control"]
    raw_api_key = page.html.find(class_="has-text-weight-bold").text.strip()
    assert ApiKey.objects.filter(api_key=hash_api_key(raw_api_key), enabled=True).exists()

    second_visit = app.get(key_url)
    assert second_visit.status_code == 302
    assert second_visit.location.endswith(members_url)


@pytest.mark.django_db
def test_organization_representative_create_hides_key_from_url(app: DjangoTestApp):
    organization = OrganizationFactory()
    app.set_user(UserFactory(is_staff=True))

    form = app.get(reverse("representative-create", args=[organization.pk])).forms["representative-form"]
    form["email"] = "api@example.com"
    form["role"] = Representative.RESOURCE_MANAGER
    form["has_api_access"] = True
    response = form.submit()

    representative = Representative.objects.get(email="api@example.com")
    assert_key_shown_once(
        app,
        response,
        reverse("representative-api-key", args=[organization.pk, representative.pk]),
        reverse("organization-members", args=[organization.pk]),
    )


@pytest.mark.django_db
def test_organization_representative_regenerate_hides_key_from_url(app: DjangoTestApp):
    organization = OrganizationFactory()
    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(Organization),
        object_id=organization.pk,
        role=Representative.RESOURCE_MANAGER,
    )
    old_key = APIKeyFactory(representative=representative, api_key=hash_api_key("old"))
    app.set_user(UserFactory(is_staff=True))

    form = app.get(reverse("representative-update", args=[organization.pk, representative.pk])).forms[
        "representative-form"
    ]
    form["has_api_access"] = True
    form["regenerate_api_key"] = True
    response = form.submit()

    assert_key_shown_once(
        app,
        response,
        reverse("representative-api-key", args=[organization.pk, representative.pk]),
        reverse("organization-members", args=[organization.pk]),
    )
    old_key.refresh_from_db()
    assert old_key.api_key != hash_api_key("old")


@pytest.mark.django_db
def test_dataset_representative_create_hides_key_from_url(app: DjangoTestApp):
    dataset = DatasetFactory()
    app.set_user(UserFactory(is_staff=True))

    form = app.get(reverse("dataset-representative-create", args=[dataset.pk])).forms["representative-form"]
    form["email"] = "api@example.com"
    form["role"] = Representative.RESOURCE_MANAGER
    form["has_api_access"] = True
    response = form.submit()

    representative = Representative.objects.get(email="api@example.com")
    assert_key_shown_once(
        app,
        response,
        reverse("dataset-representative-api-key", args=[dataset.pk, representative.pk]),
        reverse("dataset-members", args=[dataset.pk]),
    )


@pytest.mark.django_db
def test_dataset_representative_regenerate_hides_key_from_url(app: DjangoTestApp):
    dataset = DatasetFactory()
    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(Dataset),
        object_id=dataset.pk,
        role=Representative.RESOURCE_MANAGER,
    )
    APIKeyFactory(representative=representative, api_key=hash_api_key("old"))
    app.set_user(UserFactory(is_staff=True))

    form = app.get(reverse("dataset-representative-update", args=[dataset.pk, representative.pk])).forms[
        "representative-form"
    ]
    form["has_api_access"] = True
    form["regenerate_api_key"] = True
    response = form.submit()

    assert_key_shown_once(
        app,
        response,
        reverse("dataset-representative-api-key", args=[dataset.pk, representative.pk]),
        reverse("dataset-members", args=[dataset.pk]),
    )
    assert representative.apikey_set.count() == 1
