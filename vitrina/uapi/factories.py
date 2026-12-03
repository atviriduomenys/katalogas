import factory
from factory.django import DjangoModelFactory

from vitrina.uapi.models import Agent, AgentEnvironment, Deployment, DeploymentItem, RequestHistory
from vitrina.uapi import Environment
from vitrina.orgs.factories import OrganizationFactory
from vitrina.users.factories import UserFactory


class AgentFactory(DjangoModelFactory):
    class Meta:
        model = Agent
        django_get_or_create = ("organization", "title")

    # Unique, so get_or_create never returns an agent created earlier with the same random word.
    title = factory.Sequence(lambda n: f"agent-{n}")
    organization = factory.SubFactory(OrganizationFactory)


class AgentEnvironmentFactory(DjangoModelFactory):
    class Meta:
        model = AgentEnvironment
        django_get_or_create = ("agent", "environment")

    agent = factory.SubFactory(AgentFactory)
    environment = Environment.DEVELOPMENT
    is_enabled = True


class RequestHistoryFactory(DjangoModelFactory):
    class Meta:
        model = RequestHistory

    agent_environment = factory.SubFactory(AgentEnvironmentFactory)
    http_result = factory.Faker("random_int")


class DeploymentFactory(DjangoModelFactory):
    class Meta:
        model = Deployment

    environment = factory.SubFactory(AgentEnvironmentFactory)
    user = factory.SubFactory(UserFactory)
    document = factory.LazyFunction(dict)


class DeploymentItemFactory(DjangoModelFactory):
    class Meta:
        model = DeploymentItem

    deployment = factory.SubFactory(DeploymentFactory)
    service = factory.SubFactory("vitrina.datasets.factories.DatasetFactory")
    version = factory.SubFactory(
        "vitrina.structure.factories.VersionFactory", dataset=factory.SelfAttribute("..service")
    )
