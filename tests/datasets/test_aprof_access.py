"""APROF resources are viewable by everyone; only resource coordinators and managers modify them (#2866, but-10)."""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.orgs.factories import OrganizationFactory, RepresentativeFactory
from vitrina.orgs.models import Representative
from vitrina.orgs.services import Action, has_perm
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db


ACCESS_RIGHTS = [Dataset.PUBLIC, Dataset.RESTRICTED, Dataset.NON_PUBLIC, Dataset.CONFIDENTIAL]


def _aprof(is_public: bool = False, access_rights: str | None = Dataset.PUBLIC, **kwargs) -> Dataset:
    kwargs.setdefault("organization", OrganizationFactory())
    kwargs.setdefault("metadata", f"{kwargs['organization'].name}/locn")
    return DatasetFactory(
        subclass=DCATResourceSubclass.objects.get(name=DCATResourceSubclass.APROF),
        is_public=is_public,
        access_rights=access_rights,
        **kwargs,
    )


def _open_detail(app: DjangoTestApp, dataset: Dataset):
    """Open the dataset page; follow only the resource_version redirect, never a login redirect."""
    response = app.get(reverse("dataset-detail", args=[dataset.pk]), expect_errors=True)
    if response.status_code == 302 and "resource_version" in response.location:
        response = response.follow()
    return response


def _represent(user, dataset: Dataset, role: str, level: str) -> None:
    if level == "organization":
        RepresentativeFactory(
            user=user,
            organization=dataset.organization,
            role=role,
            object_id=dataset.organization.pk,
            content_type=ContentType.objects.get_for_model(dataset.organization),
        )
    else:
        RepresentativeFactory(
            user=user,
            organization=dataset.organization,
            role=role,
            object_id=dataset.pk,
            content_type=ContentType.objects.get_for_model(dataset),
        )


@pytest.mark.parametrize("access_rights", ACCESS_RIGHTS)
@pytest.mark.parametrize("is_public", [True, False])
def test_anonymous_user_can_view_an_aprof(app: DjangoTestApp, is_public: bool, access_rights: str):
    dataset = _aprof(is_public=is_public, access_rights=access_rights)

    response = _open_detail(app, dataset)

    assert response.status_code == 200
    assert response.context["dataset"] == dataset


@pytest.mark.parametrize("access_rights", ACCESS_RIGHTS)
@pytest.mark.parametrize("is_public", [True, False])
def test_authenticated_user_without_rights_can_view_an_aprof(app: DjangoTestApp, is_public: bool, access_rights: str):
    dataset = _aprof(is_public=is_public, access_rights=access_rights)
    app.set_user(UserFactory())

    response = _open_detail(app, dataset)

    assert response.status_code == 200
    assert response.context["dataset"] == dataset


@pytest.mark.parametrize("level", ["organization", "dataset"])
@pytest.mark.parametrize(
    "role",
    [Representative.RESOURCE_COORDINATOR, Representative.RESOURCE_MANAGER],
)
@pytest.mark.parametrize("access_rights", ACCESS_RIGHTS)
@pytest.mark.parametrize("is_public", [True, False])
def test_resource_coordinator_and_manager_can_view_an_aprof(
    app: DjangoTestApp, is_public: bool, access_rights: str, role: str, level: str
):
    dataset = _aprof(is_public=is_public, access_rights=access_rights)
    user = UserFactory()
    _represent(user, dataset, role, level)
    app.set_user(user)

    response = _open_detail(app, dataset)

    assert response.status_code == 200
    assert response.context["dataset"] == dataset


@pytest.mark.parametrize(
    "role",
    [Representative.RESOURCE_COORDINATOR, Representative.RESOURCE_MANAGER],
)
def test_coordinator_of_another_organization_can_view_an_aprof(app: DjangoTestApp, role: str):
    dataset = _aprof(is_public=False, access_rights=Dataset.NON_PUBLIC)
    user = UserFactory()
    _represent(user, _aprof(), role, "organization")
    app.set_user(user)

    response = _open_detail(app, dataset)

    assert response.status_code == 200
    assert response.context["dataset"] == dataset


@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_COORDINATOR,
        Representative.OPEN_DATA_MANAGER,
        Representative.OPEN_DATA_PUBLISHER,
    ],
)
@pytest.mark.parametrize("is_public", [True, False])
@pytest.mark.parametrize("access_rights", [Dataset.PUBLIC, None])
def test_open_data_roles_are_not_allowed_to_update_an_aprof(role: str, is_public: bool, access_rights: str | None):
    dataset = _aprof(is_public=is_public, access_rights=access_rights)
    user = UserFactory()
    _represent(user, dataset, role, "organization")

    assert not has_perm(user, Action.UPDATE, dataset)


@pytest.mark.parametrize(
    "role",
    [Representative.RESOURCE_COORDINATOR, Representative.RESOURCE_MANAGER],
)
@pytest.mark.parametrize("is_public", [True, False])
def test_resource_coordinator_and_manager_are_allowed_to_update_an_aprof(role: str, is_public: bool):
    dataset = _aprof(is_public=is_public)
    user = UserFactory()
    _represent(user, dataset, role, "organization")

    assert has_perm(user, Action.UPDATE, dataset)


@pytest.mark.parametrize(
    "role",
    [Representative.RESOURCE_COORDINATOR, Representative.RESOURCE_MANAGER],
)
@pytest.mark.parametrize("is_public", [True, False])
def test_resource_coordinator_and_manager_are_allowed_to_update_an_aprof_without_access_rights(
    role: str, is_public: bool
):
    dataset = _aprof(is_public=is_public, access_rights=None)
    user = UserFactory()
    _represent(user, dataset, role, "organization")

    assert has_perm(user, Action.UPDATE, dataset)


def test_anonymous_and_plain_user_are_not_allowed_to_update_an_aprof():
    dataset = _aprof(is_public=True)

    assert not has_perm(AnonymousUser(), Action.UPDATE, dataset)
    assert not has_perm(UserFactory(), Action.UPDATE, dataset)
