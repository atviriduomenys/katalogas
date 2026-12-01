"""The UAPI dataset create and name filter read and write the catalogue name column (D-064, spec 6.9)."""

import pytest
from django.contrib.contenttypes.models import ContentType
from django_webtest import DjangoTestApp
from rest_framework import status

from tests.structure.helpers import add_header_element
from tests.uapi.conftest import _build_reverse_uapi_url
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.orgs.models import Organization
from vitrina.structure import VersionStatus
from vitrina.structure.factories import MetadataFactory, VersionFactory
from vitrina.structure.models import Metadata, Model

pytestmark = pytest.mark.django_db


def _column(dataset: Dataset) -> str:
    return Dataset.objects.values_list("name", flat=True).get(pk=dataset.pk)


def _first_metadata_name(dataset: Dataset) -> str:
    rows = Metadata.objects.filter(content_type=ContentType.objects.get_for_model(Dataset), object_id=dataset.pk)
    return rows.order_by("pk").values_list("name", flat=True).first()


def test_create_sets_the_column_and_the_first_metadata_name(
    app: DjangoTestApp, organization: Organization, url_dataset: str, valid_token: str
):
    data = {
        "name": "/datasets/gov/vssa/ror/dcat/uapi/Column",
        "title": "Column UAPI",
        "description": "Column UAPI description",
        "service": True,
        "subclass": DCATResourceSubclass.SERVICE,
    }

    response = app.post(
        url_dataset,
        data,
        extra_environ={"HTTP_AUTHORIZATION": f"Bearer {valid_token}"},
    )

    assert response.status_code == status.HTTP_201_CREATED
    dataset = Dataset.objects.get(pk=response.json["_id"])
    assert _column(dataset) == _first_metadata_name(dataset) == data["name"]


def test_name_filter_lists_the_dataset_by_its_name(app: DjangoTestApp, organization: Organization, valid_token: str):
    dataset = DatasetFactory(organization=organization, metadata="test/dataset")
    add_header_element(VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT), "test/dataset")

    response = app.get(
        _build_reverse_uapi_url("uapi-dataset"),
        params={"name": "test/dataset"},
        extra_environ={"HTTP_AUTHORIZATION": f"Bearer {valid_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert [item["_id"] for item in response.json["_data"]] == [str(dataset.id)]


def test_name_filter_does_not_match_a_model_or_property_name(
    app: DjangoTestApp, organization: Organization, valid_token: str
):
    dataset = DatasetFactory(organization=organization, metadata="test/dataset")
    add_header_element(VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT), "test/dataset")
    MetadataFactory(
        dataset=dataset,
        content_type=ContentType.objects.get_for_model(Model),
        object_id=dataset.pk,
        name="test/model",
    )

    response = app.get(
        _build_reverse_uapi_url("uapi-dataset"),
        params={"name": "test/model"},
        extra_environ={"HTTP_AUTHORIZATION": f"Bearer {valid_token}"},
        expect_errors=True,
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json["code"] == "dataset_not_found"
