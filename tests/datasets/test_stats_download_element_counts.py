"""The download counts of the statistics pages sum the models of the element rows of each dataset's current version (task
35-1-09, unit 02, D-030). No test here adds a legacy `Model` row that the count must read.
"""

from datetime import datetime, timezone

import pytest
from django.urls import reverse

from tests.stats_utils import get_stats_context
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.views import JurisdictionStatsView, PublicationStatsView, QuarterStatsView, YearStatsView
from vitrina.orgs.models import Organization
from vitrina.statistics.factories import ModelDownloadStatsFactory
from vitrina.structure.factories import VersionFactory
from tests.structure.helpers import add_model_element

PUBLISHED = datetime(2023, 5, 10, 10, 0, 0, tzinfo=timezone.utc)


def _dataset_with_downloads(**kwargs):
    dataset = DatasetFactory(published=PUBLISHED, is_public=True, **kwargs)
    version = VersionFactory(dataset=dataset)
    add_model_element(version, "datasets/x/Person", "m-1")
    ModelDownloadStatsFactory(model="datasets/x/Person", model_requests=7, model_objects=70)
    return dataset


@pytest.mark.django_db
def test_publication_download_count_sums_the_element_models():
    _dataset_with_downloads()

    ctx = get_stats_context(
        PublicationStatsView,
        reverse("dataset-stats-published"),
        params={"indicator": "download-request-count"},
    )

    assert sum(ctx["year_stats"].values()) == 7


@pytest.mark.django_db
def test_year_download_count_sums_the_element_models():
    _dataset_with_downloads()

    ctx = get_stats_context(
        YearStatsView,
        reverse("dataset-stats-publication-year", kwargs={"year": 2023}),
        params={"indicator": "download-request-count"},
        year=2023,
    )

    assert sum(ctx["year_stats"].values()) == 7


@pytest.mark.django_db
def test_quarter_download_count_sums_the_element_models():
    _dataset_with_downloads()

    ctx = get_stats_context(
        QuarterStatsView,
        reverse("dataset-stats-publication-quarter", kwargs={"quarter": "2023-Q2"}),
        params={"indicator": "download-request-count"},
        quarter="2023-Q2",
    )

    assert sum(ctx["year_stats"].values()) == 7


@pytest.mark.django_db
def test_jurisdiction_download_count_sums_the_element_models():
    parent = Organization.add_root(
        title="Parent Org",
        name="datasets/gov/test/jur/parent/",
        company_code="JURPAR0001",
        email="jurparent@test.lt",
        phone="+37060100000",
        address="Parent St 1",
        is_public=True,
        version=1,
    )
    child = parent.add_child(
        title="Child Org",
        name="datasets/gov/test/jur/child/",
        company_code="JURCHILD01",
        email="child@test.lt",
        phone="+37060100001",
        address="Child St 1",
        is_public=True,
        version=1,
    )
    _dataset_with_downloads(organization=child)

    ctx = get_stats_context(
        JurisdictionStatsView,
        reverse("dataset-stats-jurisdiction-children", kwargs={"pk": parent.pk}),
        params={"indicator": "download-request-count", "sort": "sort-desc"},
        pk=parent.pk,
    )

    assert sum(item["count"] for item in ctx["jurisdiction_data"]) == 7
