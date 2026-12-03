from datetime import datetime, timezone

import pytest
from django.db import IntegrityError

from vitrina.datasets.factories import DatasetFactory
from vitrina.structure.factories import VersionFactory
from vitrina.uapi.factories import AgentEnvironmentFactory, DeploymentFactory, DeploymentItemFactory
from vitrina.uapi.models import Deployment, DeploymentImmutableError, DeploymentItem


pytestmark = pytest.mark.django_db


def test_deployment_cannot_be_changed_after_it_is_saved():
    deployment = DeploymentFactory(document={"version": 1})

    deployment.document = {"version": 2}
    with pytest.raises(DeploymentImmutableError):
        deployment.save()

    assert Deployment.objects.get(pk=deployment.pk).document == {"version": 1}


def test_deployment_cannot_be_changed_with_a_queryset_update():
    deployment = DeploymentFactory(document={"version": 1})

    with pytest.raises(DeploymentImmutableError):
        Deployment.objects.filter(pk=deployment.pk).update(document={"version": 2})

    assert Deployment.objects.get(pk=deployment.pk).document == {"version": 1}


def test_deployment_item_is_unique_per_deployment_service_and_version():
    item = DeploymentItemFactory()

    with pytest.raises(IntegrityError):
        DeploymentItem.objects.create(deployment=item.deployment, service=item.service, version=item.version)


def test_same_version_can_be_deployed_again_in_another_deployment():
    item = DeploymentItemFactory()
    other = DeploymentFactory(environment=item.deployment.environment)

    DeploymentItem.objects.create(deployment=other, service=item.service, version=item.version)

    assert DeploymentItem.objects.filter(version=item.version).count() == 2


def test_last_deployment_is_the_one_with_highest_deployed():
    environment = AgentEnvironmentFactory()
    DeploymentFactory(environment=environment, deployed=datetime(2026, 1, 10, tzinfo=timezone.utc))
    last = DeploymentFactory(environment=environment, deployed=datetime(2026, 3, 1, tzinfo=timezone.utc))
    DeploymentFactory(environment=environment, deployed=datetime(2026, 2, 1, tzinfo=timezone.utc))

    assert Deployment.objects.last_for_environment(environment) == last


def test_last_deployment_ignores_creation_order():
    environment = AgentEnvironmentFactory()
    newer = DeploymentFactory(environment=environment, deployed=datetime(2026, 3, 1, tzinfo=timezone.utc))
    DeploymentFactory(environment=environment, deployed=datetime(2026, 1, 1, tzinfo=timezone.utc))

    assert Deployment.objects.last_for_environment(environment) == newer


def test_last_deployment_is_per_environment():
    environment = AgentEnvironmentFactory()
    other_environment = AgentEnvironmentFactory()
    last = DeploymentFactory(environment=environment, deployed=datetime(2026, 1, 1, tzinfo=timezone.utc))
    DeploymentFactory(environment=other_environment, deployed=datetime(2026, 5, 1, tzinfo=timezone.utc))

    assert Deployment.objects.last_for_environment(environment) == last


def test_last_deployment_is_none_without_deployments():
    environment = AgentEnvironmentFactory()

    assert Deployment.objects.last_for_environment(environment) is None


def test_deployment_item_points_to_service_and_version():
    service = DatasetFactory()
    version = VersionFactory(dataset=service)
    item = DeploymentItemFactory(service=service, version=version)

    assert DeploymentItem.objects.get(pk=item.pk).version == version
    assert list(item.deployment.items.all()) == [item]
