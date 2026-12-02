"""The UAPI dataset and distribution lists take their rows from the element rows (task 35-1-13 unit 08, D-059).

The `Metadata` join is gone from the content-type checks: a dataset is listed through its current version's header row,
a distribution through its own version's resource row. The dataset `name` filter stays on `Metadata` (D-040).
"""

import pytest
from django.contrib.contenttypes.models import ContentType
from django_webtest import DjangoTestApp
from rest_framework import status

from tests.structure.helpers import metadata_of
from tests.structure.helpers import add_distribution_element, add_header_element
from tests.uapi.conftest import _build_reverse_uapi_url
from vitrina.datasets.models import Dataset
from vitrina.orgs.models import Organization
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.models import DatasetDistribution
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Metadata

pytestmark = pytest.mark.django_db


def _ids(response) -> list[str]:
    return [item["_id"] for item in response.json["_data"]]


def _dataset_list(app: DjangoTestApp, token: str, params=None):
    return app.get(
        _build_reverse_uapi_url("uapi-dataset"),
        params=params or {},
        extra_environ={"HTTP_AUTHORIZATION": f"Bearer {token}"},
    )


def _distribution_list(app: DjangoTestApp, token: str, params=None):
    return app.get(
        _build_reverse_uapi_url("uapi-distribution"),
        params=params or {},
        extra_environ={"HTTP_AUTHORIZATION": f"Bearer {token}"},
    )


def test_dataset_is_listed_by_its_current_header_row_without_a_metadata_row(
    app: DjangoTestApp, organization: Organization, valid_token: str
):
    from vitrina.datasets.factories import DatasetFactory

    dataset = DatasetFactory(organization=organization)
    metadata_of(dataset).all().delete()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    add_header_element(version, "test/dataset")

    response = _dataset_list(app, valid_token)

    assert response.status_code == status.HTTP_200_OK
    assert _ids(response) == [str(dataset.id)]


def test_dataset_with_a_header_only_in_an_older_version_is_not_listed(
    app: DjangoTestApp, organization: Organization, valid_token: str
):
    from vitrina.datasets.factories import DatasetFactory

    listed = DatasetFactory(organization=organization)
    add_header_element(VersionFactory(dataset=listed, draft=True, status=VersionStatus.DRAFT), "test/listed")
    dataset = DatasetFactory(organization=organization)
    older = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, major=1, minor=0, patch=0)
    add_header_element(older, "test/dataset")
    VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT, major=2, minor=0, patch=0, parent=older)

    response = _dataset_list(app, valid_token)

    assert response.status_code == status.HTTP_200_OK
    assert _ids(response) == [str(listed.id)]


def test_distribution_is_listed_by_its_own_version_resource_row_without_a_metadata_row(
    app: DjangoTestApp, organization: Organization, dataset: Dataset, valid_token: str
):
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    distribution = DatasetDistributionFactory(dataset=dataset, metadata_version=version, element_uuid="5c1e0a8e-d1")
    add_distribution_element(version, "test/dataset/TestModel/TestDistribution", uuid_=distribution.element_uuid)
    Metadata.objects.filter(content_type=ContentType.objects.get_for_model(DatasetDistribution)).delete()

    response = _distribution_list(app, valid_token)

    assert response.status_code == status.HTTP_200_OK
    assert _ids(response) == [str(distribution.id)]


def test_distribution_name_filter_reads_the_element_name_of_its_own_version(
    app: DjangoTestApp, organization: Organization, dataset: Dataset, valid_token: str
):
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    first = DatasetDistributionFactory(dataset=dataset, metadata_version=version, element_uuid="5c1e0a8e-d2")
    second = DatasetDistributionFactory(dataset=dataset, metadata_version=version, element_uuid="5c1e0a8e-d3")
    add_distribution_element(version, "test/dataset/TestModel/First", uuid_=first.element_uuid)
    add_distribution_element(version, "test/dataset/TestModel/Second", uuid_=second.element_uuid)
    Metadata.objects.filter(content_type=ContentType.objects.get_for_model(DatasetDistribution)).delete()

    response = _distribution_list(app, valid_token, params={"name": "test/dataset/TestModel/Second"})

    assert response.status_code == status.HTTP_200_OK
    assert _ids(response) == [str(second.id)]
