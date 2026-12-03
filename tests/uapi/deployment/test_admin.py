from http import HTTPStatus

import pytest
from django.urls import reverse
from django_webtest import DjangoTestApp

from vitrina.uapi.factories import DeploymentFactory
from vitrina.uapi.models import Deployment
from vitrina.users.models import User


pytestmark = pytest.mark.django_db


@pytest.fixture
def superuser() -> User:
    return User.objects.create_superuser(email="admin@gmail.com", password="test123")


def test_superuser_cannot_add_deployment_in_admin(app: DjangoTestApp, superuser: User):
    app.set_user(superuser)

    response = app.get(reverse("admin:vitrina_uapi_deployment_add"), expect_errors=True)

    assert response.status_code == HTTPStatus.FORBIDDEN


def test_superuser_cannot_delete_deployment_in_admin(app: DjangoTestApp, superuser: User):
    deployment = DeploymentFactory()
    app.set_user(superuser)

    response = app.get(reverse("admin:vitrina_uapi_deployment_delete", args=[deployment.pk]), expect_errors=True)

    assert response.status_code == HTTPStatus.FORBIDDEN
    assert Deployment.objects.filter(pk=deployment.pk).exists()
