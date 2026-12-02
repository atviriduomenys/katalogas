"""The dataset pages, the statistics and the form of a dataset read the element rows of the current version (task 35-1-09,
unit 02, spec 6.9, D-030, D-035, D-038).

The legacy `Model` rows and their `Metadata` rows are added here only where a test says so, to show they are not read.
"""

import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp
from reversion import create_revision

from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.datasets.services import DynamicResourceService
from vitrina.datasets.views import DatasetDetailView, DatasetStatsView
from vitrina.settings import SPINTA_SERVER_URL
from vitrina.statistics.factories import ModelDownloadStatsFactory
from vitrina.statistics.services import _update_dataset_maturity_level_and_object_count_stats
from vitrina.structure import VersionStatus
from vitrina.structure.element_reads import element_child
from vitrina.structure.factories import MetadataFactory, ModelFactory, VersionFactory
from vitrina.structure.models import Model, ModelElement
from vitrina.users.factories import UserFactory
from tests.structure.helpers import add_model_element


def _draft(dataset):
    return VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)


def _model_url(name: str) -> str:
    return f"{SPINTA_SERVER_URL}/{name}"


@pytest.mark.django_db
def test_json_ld_names_the_model_of_the_element_rows():
    dataset = DatasetFactory()
    version = _draft(dataset)
    add_model_element(version, "datasets/x/Person", "m-1")

    view = DatasetDetailView()
    view.get_data_url = lambda: "https://example.test/datasets/x/Person"
    json_ld = json.loads(view.get_json_ld_from_dataset(dataset))

    urls = [item["contentUrl"] for item in json_ld.get("distribution") or []]
    assert f"{_model_url('datasets/x/Person')}?format(csv)" in urls


@pytest.mark.django_db
def test_json_ld_has_no_model_url_for_a_legacy_model_row_alone():
    dataset = DatasetFactory()
    version = _draft(dataset)
    model = ModelFactory(dataset=dataset, metadata_version=version)
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="datasets/x/Person",
        metadata_version=version,
    )

    view = DatasetDetailView()
    view.get_data_url = lambda: "https://example.test/datasets/x/Person"
    json_ld = json.loads(view.get_json_ld_from_dataset(dataset))

    assert json_ld.get("distribution") is None


@pytest.mark.django_db
def test_dataset_history_lists_no_legacy_model_entries(app: DjangoTestApp):
    user = UserFactory()
    dataset = DatasetFactory(is_public=True, access_rights=Dataset.PUBLIC)
    version = _draft(dataset)
    with create_revision():
        model = ModelFactory(dataset=dataset, metadata_version=version)
        MetadataFactory(
            content_type=ContentType.objects.get_for_model(model),
            object_id=model.pk,
            dataset=dataset,
            name="datasets/x/LegacyOnly",
            metadata_version=version,
        )
    app.set_user(user)

    resp = app.get(reverse("dataset-history", args=[dataset.pk]), expect_errors=True)

    assert resp.status_code == 200
    names = {repr_ for entry in resp.context["history"] for repr_, _ in entry["action"]["objects"]}
    assert not any("LegacyOnly" in name for name in names)


@pytest.mark.django_db
def test_download_indicator_counts_the_models_of_the_element_rows():
    dataset = DatasetFactory()
    version = _draft(dataset)
    add_model_element(version, "datasets/x/Person", "m-1")
    ModelDownloadStatsFactory(model="datasets/x/Person", model_requests=7, model_objects=70)

    rows = DatasetStatsView().get_data_for_indicator(
        "download-request-count", ["model"], Dataset.objects.filter(pk=dataset.pk)
    )

    assert sum(row["count"] for row in rows) == 7


@pytest.mark.django_db
def test_dynamic_resource_retrieve_data_reads_the_model_rows_of_the_version():
    dataset = DatasetFactory()
    version = _draft(dataset)
    add_model_element(version, "datasets/x/Person", "m-1")
    service = DynamicResourceService(dataset, version)

    data = service.retrieve_data(dataset.pk, version, "Person", "CSV")

    assert data["get_download_url"] == _model_url("datasets/x/Person/:format/csv")


@pytest.mark.django_db
def test_a_dataset_rename_renames_the_model_elements_of_the_drafts_and_not_a_released_version(app: DjangoTestApp):
    """The model names of each draft follow a dataset rename, and a released version keeps its names (D-082)."""
    dataset = DatasetFactory()
    draft = _draft(dataset)
    released = VersionFactory(dataset=dataset, status=VersionStatus.STABLE)
    add_model_element(draft, "old/Person", "m-1")
    add_model_element(released, "old/Person", "m-2")
    new_name = f"{dataset.organization.name}renamed"
    user = UserFactory(is_staff=True)
    app.set_user(user)

    form = app.get(reverse("dataset-change", kwargs={"pk": dataset.id})).forms["dataset-form"]
    form["name"] = new_name
    form.submit()

    assert element_child(draft, ModelElement, "m-1").name == f"{new_name}/Person"
    assert element_child(released, ModelElement, "m-2").name == "old/Person"


@pytest.mark.django_db
def test_a_dataset_rename_does_not_rename_a_model_without_an_element_row(app: DjangoTestApp):
    dataset = DatasetFactory()
    version = _draft(dataset)
    meta = MetadataFactory(
        content_type=ContentType.objects.get_for_model(Model),
        object_id=0,
        dataset=dataset,
        uuid="m-legacy",
        name="old/Orphan",
        metadata_version=version,
    )
    new_name = f"{dataset.organization.name}renamed"
    user = UserFactory(is_staff=True)
    app.set_user(user)

    form = app.get(reverse("dataset-change", kwargs={"pk": dataset.id})).forms["dataset-form"]
    form["name"] = new_name
    form.submit()

    meta.refresh_from_db()
    assert meta.name == "old/Orphan"


@pytest.mark.django_db
def test_object_count_is_asked_for_the_model_names_of_the_element_rows():
    dataset = DatasetFactory(published=datetime(2023, 5, 10, 10, 0, 0, tzinfo=timezone.utc))
    version = _draft(dataset)
    add_model_element(version, "datasets/x/Person", "m-1")

    with patch("vitrina.statistics.services._fetch_object_count", return_value=3) as fetch:
        _update_dataset_maturity_level_and_object_count_stats({}, [dataset])

    fetch.assert_called_once_with("datasets/x/Person")
