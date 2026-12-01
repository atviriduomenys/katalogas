"""A request on a model or a property is keyed by the element uuid (D-036)."""

import pytest
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.test_element_rows import add_model, add_property
from django.contrib.contenttypes.models import ContentType

from vitrina.datasets.factories import DatasetFactory
from vitrina.orgs.factories import OrganizationFactory
from vitrina.requests.factories import RequestFactory
from vitrina.requests.models import RequestObject
from vitrina.requests.tasks.escalation import get_organization_from_request_object
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Model, VersionElement
from vitrina.users.factories import UserFactory


def _draft(dataset):
    return VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)


@pytest.mark.django_db
def test_model_request_is_listed_on_the_dataset_request_list(app: DjangoTestApp):
    app.set_user(UserFactory(is_superuser=True))
    dataset = DatasetFactory()
    version = _draft(dataset)
    add_model(version, "m-1", "datasets/x/Person")
    request = RequestFactory()
    RequestObject.objects.create(request=request, element_uuid="m-1")

    resp = app.get(reverse("dataset-requests", args=[dataset.pk]))

    assert [ro.request for ro in resp.context["requests"]] == [request]
    assert not Model.objects.exists()


@pytest.mark.django_db
def test_property_request_is_listed_on_the_dataset_request_list(app: DjangoTestApp):
    app.set_user(UserFactory(is_superuser=True))
    dataset = DatasetFactory()
    version = _draft(dataset)
    add_model(version, "m-1", "datasets/x/Person")
    add_property(version, "p-1", "m-1", "id")
    request = RequestFactory()
    RequestObject.objects.create(request=request, element_uuid="p-1")

    resp = app.get(reverse("dataset-requests", args=[dataset.pk]))

    assert [ro.request for ro in resp.context["requests"]] == [request]


@pytest.mark.django_db
def test_request_of_a_gone_element_is_not_listed_on_the_dataset_request_list(app: DjangoTestApp):
    app.set_user(UserFactory(is_superuser=True))
    dataset = DatasetFactory()
    version = _draft(dataset)
    add_model(version, "m-1", "datasets/x/Person")
    RequestObject.objects.create(request=RequestFactory(), element_uuid="m-gone")

    resp = app.get(reverse("dataset-requests", args=[dataset.pk]))

    assert list(resp.context["requests"]) == []


@pytest.mark.django_db
def test_model_request_detail_lists_the_dataset_of_the_element(app: DjangoTestApp):
    app.set_user(UserFactory(is_superuser=True))
    dataset = DatasetFactory()
    version = _draft(dataset)
    add_model(version, "m-1", "datasets/x/Person")
    request = RequestFactory()
    RequestObject.objects.create(request=request, element_uuid="m-1")

    resp = app.get(reverse("request-datasets", args=[request.pk]))

    assert list(resp.context["datasets"]) == [dataset]


@pytest.mark.django_db
def test_request_of_a_gone_element_is_not_listed_on_the_request_detail(app: DjangoTestApp):
    app.set_user(UserFactory(is_superuser=True))
    dataset = DatasetFactory()
    version = _draft(dataset)
    add_model(version, "m-1", "datasets/x/Person")
    request = RequestFactory()
    RequestObject.objects.create(request=request, element_uuid="m-gone")

    resp = app.get(reverse("request-datasets", args=[request.pk]))

    assert list(resp.context["datasets"]) == []


@pytest.mark.django_db
def test_escalation_organization_of_an_element_request_is_the_dataset_organization():
    organization = OrganizationFactory()
    dataset = DatasetFactory(organization=organization)
    version = _draft(dataset)
    add_model(version, "m-1", "datasets/x/Person")
    row = VersionElement.objects.get(version=version, uuid="m-1")
    request_object = RequestObject.objects.create(
        request=RequestFactory(),
        content_type=ContentType.objects.get_for_model(VersionElement),
        object_id=row.pk,
        element_uuid="m-1",
    )

    assert get_organization_from_request_object(request_object) == organization
