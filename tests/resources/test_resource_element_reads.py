"""The resource page and the resource forms read the resource's element row in its version (task 35-1-09, unit 02, D-028).

The resources of these tests have no `Metadata` row: the name, the access, the level and the models come from the
element rows (`DistributionElement`, `ParamElement`, `ModelElement`) of the version.
"""

import pytest
from django.urls import reverse
from django_webtest import DjangoTestApp

from vitrina.datasets.factories import DatasetFactory
from vitrina.dcat.forms.distribution_forms import DatasetDistributionForm
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.forms import DatasetResourceForm
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import DistributionElement, ParamElement
from tests.structure.helpers import add_element_row, add_model_element


def _resource_with_element(dataset, version, uuid_: str = "d-1", name: str = "data.csv", **values):
    element = DistributionElement.objects.create(uuid=uuid_, name=name, **values)
    add_element_row(version, element, uuid_, name)
    return DatasetDistributionFactory(dataset=dataset, metadata_version=version, element_uuid=uuid_)


@pytest.mark.django_db
def test_resource_page_lists_the_models_of_its_element_rows(app: DjangoTestApp):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    resource = _resource_with_element(dataset, version)
    add_model_element(version, "x/Person", "m-1", distribution_uuid="d-1")

    resp = app.get(reverse("resource-detail", args=[dataset.pk, version.pk, resource.pk]))

    assert [model.uuid for model in resp.context["models"]] == ["m-1"]


@pytest.mark.django_db
def test_resource_page_finds_its_params_by_the_element_uuid(app: DjangoTestApp):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    resource = _resource_with_element(dataset, version)
    param = ParamElement.objects.create(uuid="p-1", name="sep", owner_uuid="d-1")
    add_element_row(version, param, "p-1", "sep", parent_uuid="d-1")

    resp = app.get(reverse("resource-detail", args=[dataset.pk, version.pk, resource.pk]))

    assert resp.context["params_resource"] == "data.csv"
    assert [param.name for param, _ in resp.context["params"]] == ["sep"]


@pytest.mark.django_db
def test_resource_form_takes_the_name_access_and_level_from_the_element_row():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    resource = _resource_with_element(dataset, version, access="public", level_given=3)

    form = DatasetResourceForm(dataset, instance=resource)

    assert form.initial["name"] == "data.csv"
    assert form.initial["access"] == 2
    assert form.initial["level"] == 3


@pytest.mark.django_db
def test_distribution_form_takes_the_name_from_the_element_row():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset)
    resource = _resource_with_element(dataset, version)

    form = DatasetDistributionForm(dataset, instance=resource)

    assert form.initial["name"] == "data.csv"
