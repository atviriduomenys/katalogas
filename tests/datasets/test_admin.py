import csv
import io
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from django.contrib.admin.sites import AdminSite
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.html import escape

from vitrina.classifiers.factories import FrequencyFactory
from vitrina.datasets.admin import DatasetReportAdmin
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.orgs.factories import OrganizationFactory, RepresentativeFactory
from vitrina.orgs.models import Representative
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.models import DatasetDistribution
from vitrina.users.factories import UserFactory

XSS_PAYLOAD = "<script>alert('xss')</script>"


@pytest.mark.django_db
class TestDatasetReportAdminXSS:
    def setup_method(self):
        self.admin = DatasetReportAdmin(Dataset, AdminSite())

    def test_coordinators_display_escapes_email(self):
        dataset = DatasetFactory()
        RepresentativeFactory(
            content_object=dataset,
            role=Representative.OPEN_DATA_COORDINATOR,
            email=XSS_PAYLOAD,
        )

        result = self.admin.coordinators_display(dataset)

        assert XSS_PAYLOAD not in str(result)
        assert escape(XSS_PAYLOAD) in str(result)

    def test_managers_display_escapes_email(self):
        dataset = DatasetFactory()
        RepresentativeFactory(
            content_object=dataset,
            role=Representative.OPEN_DATA_MANAGER,
            email=XSS_PAYLOAD,
        )

        result = self.admin.managers_display(dataset)

        assert XSS_PAYLOAD not in str(result)
        assert escape(XSS_PAYLOAD) in str(result)


REPORT_URL = "/admin/vitrina_datasets/datasetreport/"


def _dataset_updated(days_ago: int, hours: int | None) -> Dataset:
    dataset = DatasetFactory(frequency=FrequencyFactory(hours=hours))
    distribution = DatasetDistributionFactory(dataset=dataset, uapi_format=True)
    DatasetDistribution.objects.filter(pk=distribution.pk).update(
        data_last_updated=timezone.now() - timedelta(days=days_ago)
    )
    return dataset


@pytest.fixture
def report_client(client):
    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    return client


@pytest.mark.django_db
def test_report_late_filter(report_client):
    late = _dataset_updated(days_ago=10, hours=24)
    on_time = _dataset_updated(days_ago=10, hours=8760)
    without_period = _dataset_updated(days_ago=10, hours=None)
    without_distribution = DatasetFactory(frequency=FrequencyFactory(hours=24))

    def report_ids(params: dict[str, str]) -> set[int]:
        response = report_client.get(REPORT_URL, params, secure=True)
        return {dataset.pk for dataset in response.context_data["cl"].result_list}

    not_late = {on_time.pk, without_period.pk, without_distribution.pk}
    created = {late.pk, *not_late}
    assert report_ids({"late": "yes"}) & created == {late.pk}
    assert report_ids({"late": "no"}) & created == not_late
    assert report_ids({}) & created == created


@pytest.mark.django_db
def test_report_search(report_client):
    by_title = DatasetFactory(title="Upių tinklas")
    by_representative = DatasetFactory()
    RepresentativeFactory(content_object=by_representative, email="upiu@example.com")
    by_vda_representative = DatasetFactory()
    by_vda_representative.tags = "vda"
    by_vda_representative.save()
    RepresentativeFactory(content_object=by_vda_representative.organization, email="ona@stat.gov.lt")
    without_vda_tag = DatasetFactory()
    RepresentativeFactory(content_object=without_vda_tag.organization, email="ona@stat.gov.lt")

    def report_ids(search: str) -> list[int]:
        response = report_client.get(REPORT_URL, {"q": search}, secure=True)
        return [dataset.pk for dataset in response.context_data["cl"].result_list]

    assert report_ids("upių tinkl") == [by_title.pk]
    assert report_ids("upiu@example.com") == [by_representative.pk]
    assert report_ids("ona@stat.gov.lt") == [by_vda_representative.pk]


@pytest.mark.django_db
def test_report_export_row(report_client):
    dataset = _dataset_updated(days_ago=10, hours=24)
    root = OrganizationFactory(title="Root")
    dataset.organization = root.add_child(instance=OrganizationFactory.build(title="Child"))
    dataset.tags = "VDA"
    dataset.save()
    RepresentativeFactory(content_object=dataset, role=Representative.OPEN_DATA_COORDINATOR, email="c@example.com")
    RepresentativeFactory(content_object=dataset, role=Representative.OPEN_DATA_MANAGER, email="m@example.com")
    RepresentativeFactory(content_object=dataset.organization, email="v@stat.gov.lt")

    response = report_client.get(REPORT_URL, {"format": "csv"}, secure=True)
    content = b"".join(response.streaming_content).decode("utf-8-sig")
    [row] = [
        row for row in csv.reader(io.StringIO(content), delimiter=";") if row[6].endswith(dataset.get_absolute_url())
    ]

    assert row[0:2] == ["Root", "Child"]
    assert row[3:6] == ["c@example.com", "m@example.com", "v@stat.gov.lt"]
    assert row[-1] == "9"


@pytest.mark.django_db
@pytest.mark.parametrize("params", [{}, {"late": "yes"}, {"format": "csv"}])
def test_report_query_count_does_not_grow_with_rows(report_client, params):
    def count_queries() -> int:
        with CaptureQueriesContext(connection) as queries:
            response = report_client.get(REPORT_URL, params, secure=True)
            if response.streaming:
                b"".join(response.streaming_content)
        return len(queries)

    _dataset_updated(days_ago=10, hours=24)
    count_queries()
    one_row = count_queries()
    for _ in range(4):
        _dataset_updated(days_ago=10, hours=24)

    assert count_queries() == one_row


@pytest.mark.django_db
def test_spinta_modified_display_uses_stored_date():
    dataset = DatasetFactory()
    distribution = DatasetDistributionFactory(dataset=dataset, uapi_format=True)
    distribution.data_last_updated = datetime(2026, 5, 14, 6, 12, tzinfo=UTC)
    distribution.save()

    with patch("vitrina.structure.services.requests.get") as mock_get:
        result = DatasetReportAdmin(Dataset, AdminSite()).spinta_modified_display(dataset)

    mock_get.assert_not_called()
    assert result == "2026-05-14 09:12"


@pytest.mark.django_db
def test_spinta_modified_display_ignores_other_distributions():
    dataset = DatasetFactory()
    distribution = DatasetDistributionFactory(dataset=dataset)
    distribution.data_last_updated = timezone.now()
    distribution.save()

    assert DatasetReportAdmin(Dataset, AdminSite()).spinta_modified_display(dataset) == "-"
