import factory
from factory.django import DjangoModelFactory

from vitrina.datasets.factories import DatasetFactory
from vitrina.orgs.factories import OrganizationFactory
from vitrina.plans.models import Plan, PlanDataset


class PlanFactory(DjangoModelFactory):
    class Meta:
        model = Plan
        django_get_or_create = ("title",)

    title = factory.Sequence(lambda n: f"plan-{n}")
    receiver = factory.SubFactory(OrganizationFactory)


class PlanDatasetFactory(DjangoModelFactory):
    class Meta:
        model = PlanDataset

    plan = factory.SubFactory(PlanFactory)
    dataset = factory.SubFactory(DatasetFactory)
