"""The request counts of a model or a property come from the element rows of the latest version (D-030, D-036)."""

import pytest
from django.utils import timezone as dj_timezone

from tests.structure.test_element_rows import add_model, add_property
from vitrina.datasets.factories import DatasetFactory
from vitrina.requests.factories import RequestFactory
from vitrina.requests.models import RequestObject
from vitrina.statistics.services import _get_requests
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Model


@pytest.mark.django_db
def test_model_and_property_requests_count_once_per_request_and_dataset():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "datasets/x/Person")
    add_property(version, "p-1", "m-1", "id")
    request = RequestFactory()
    RequestObject.objects.create(request=request, element_uuid="m-1")
    RequestObject.objects.create(request=request, element_uuid="p-1")
    RequestObject.objects.create(request=RequestFactory(), element_uuid="m-1")
    RequestObject.objects.create(request=RequestFactory(), element_uuid="m-gone")

    counts = _get_requests()

    expected_date = dj_timezone.localtime(request.created).date()
    assert counts == [{"date": expected_date, "dataset_id": dataset.pk, "count": 2}]
    assert not Model.objects.exists()


@pytest.mark.django_db
def test_model_request_is_not_counted_through_an_older_version():
    dataset = DatasetFactory()
    old = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, major=1)
    add_model(old, "m-1", "datasets/x/Person")
    VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, major=2)
    RequestObject.objects.create(request=RequestFactory(), element_uuid="m-1")

    assert _get_requests() == []

