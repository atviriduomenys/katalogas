from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from vitrina.classifiers.factories import FrequencyFactory
from vitrina.datasets.factories import DatasetFactory
from vitrina.resources.factories import DatasetDistributionFactory, FileFormat
from vitrina.resources.models import DatasetDistribution, FormatName
from vitrina.resources.tasks import _fetch_spinta_last_modified, update_spinta_distribution_dates


@pytest.mark.django_db
def test_task_runs_without_errors():
    with patch("vitrina.resources.tasks._fetch_spinta_last_modified", return_value=None):
        update_spinta_distribution_dates()


@pytest.mark.django_db
def test_task_updates_data_last_updated():
    dataset = DatasetFactory()
    distribution = DatasetDistributionFactory(dataset=dataset, uapi_format=True)
    distribution.data_last_updated = None
    distribution.save(update_fields=["data_last_updated"])

    new_date = timezone.now()
    with patch("vitrina.resources.tasks._fetch_spinta_last_modified", return_value=new_date):
        update_spinta_distribution_dates()

    distribution.refresh_from_db()
    assert distribution.data_last_updated == new_date


@pytest.mark.django_db
def test_task_checks_distribution_before_update_period_ends():
    dataset = DatasetFactory(frequency=FrequencyFactory(hours=8760))
    distribution = DatasetDistributionFactory(dataset=dataset, uapi_format=True)
    distribution.data_last_updated = timezone.now() - timedelta(days=30)
    distribution.save(update_fields=["data_last_updated"])

    new_date = timezone.now()
    with patch("vitrina.resources.tasks._fetch_spinta_last_modified", return_value=new_date):
        update_spinta_distribution_dates()

    distribution.refresh_from_db()
    assert distribution.data_last_updated == new_date


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("download_url", "is_checked"),
    [
        ("https://get.data.gov.lt/datasets/gov/ns/Model", True),
        ("https://example.com/api", False),
    ],
)
def test_task_checks_api_distributions_only_on_spinta(settings, download_url, is_checked):
    settings.SPINTA_SERVER_URL = "https://get.data.gov.lt"
    DatasetDistributionFactory(format=FileFormat(extension=FormatName.API), download_url=download_url)

    with patch("vitrina.resources.tasks._fetch_spinta_last_modified", return_value=None) as mock_fetch:
        update_spinta_distribution_dates()

    assert mock_fetch.called is is_checked


@pytest.mark.django_db
def test_task_continues_after_a_failed_distribution():
    DatasetDistributionFactory(dataset=DatasetFactory(), uapi_format=True)
    DatasetDistributionFactory(dataset=DatasetFactory(), uapi_format=True)
    new_date = timezone.now()

    with patch("vitrina.resources.tasks._fetch_spinta_last_modified", side_effect=[ValueError, new_date]):
        update_spinta_distribution_dates()

    assert DatasetDistribution.objects.filter(data_last_updated=new_date).count() == 1


@pytest.mark.django_db
def test_task_does_not_update_when_spinta_returns_older_date():
    dataset = DatasetFactory()
    distribution = DatasetDistributionFactory(dataset=dataset, uapi_format=True)
    current_date = timezone.now() - timedelta(days=1)
    distribution.data_last_updated = current_date
    distribution.save(update_fields=["data_last_updated"])

    older_date = current_date - timedelta(days=5)
    with patch("vitrina.resources.tasks._fetch_spinta_last_modified", return_value=older_date):
        update_spinta_distribution_dates()

    distribution.refresh_from_db()
    assert distribution.data_last_updated == current_date


def _mock_distribution_with_models(*full_names: str) -> MagicMock:
    distribution = MagicMock()
    distribution.pk = 42
    distribution.download_url = ""
    models = [MagicMock(full_name=name) for name in full_names]
    distribution.dataset.model_set.all.return_value.__iter__.return_value = iter(models)
    distribution.dataset.model_set.all.return_value.exists.return_value = bool(models)
    return distribution


def test_fetch_requests_normalized_changes_last_row_url():
    distribution = _mock_distribution_with_models("gov/vmi/ja_nepriemokos/NepriemokosSuma")

    with patch("vitrina.structure.services.requests.get") as mock_get:
        mock_get.return_value.content = b'{"_data": [{"_created": "2026-05-14T06:12:15.722841"}]}'
        _fetch_spinta_last_modified(distribution)

    requested_url = mock_get.call_args.args[0]
    assert requested_url.endswith("/gov/vmi/ja_nepriemokos/NepriemokosSuma/:changes/-1/?")
    assert "//" not in requested_url.split("://", 1)[1]


def test_fetch_returns_max_across_all_models():
    # A dataset can have multiple models; data_last_updated should reflect the
    # most recent change across all of them, not just the first model.
    distribution = _mock_distribution_with_models("ns/ModelA", "ns/ModelB", "ns/ModelC")

    responses = {
        "ns/ModelA": {"_data": [{"_created": "2026-01-01T00:00:00"}]},
        "ns/ModelB": {"_data": [{"_created": "2026-05-14T06:12:15"}]},  # newest
        "ns/ModelC": {"_data": [{"_created": "2025-06-01T00:00:00"}]},
    }

    with patch("vitrina.resources.tasks.get_data_from_spinta") as mock_get:
        mock_get.side_effect = lambda name, *a, **kw: responses[name]
        result = _fetch_spinta_last_modified(distribution)

    assert mock_get.call_count == 3
    assert result.isoformat().startswith("2026-05-14T06:12:15")


def test_fetch_tolerates_errors_from_individual_models():
    # If one model's :changes query errors, the task should still use the
    # newest timestamp from the models that did respond.
    distribution = _mock_distribution_with_models("ns/Broken", "ns/Working")

    responses = {
        "ns/Broken": {"errors": ["some upstream failure"]},
        "ns/Working": {"_data": [{"_created": "2026-05-14T06:12:15"}]},
    }

    with patch("vitrina.resources.tasks.get_data_from_spinta") as mock_get:
        mock_get.side_effect = lambda name, *a, **kw: responses[name]
        result = _fetch_spinta_last_modified(distribution)

    assert result.isoformat().startswith("2026-05-14T06:12:15")


def test_fetch_finds_models_from_distribution_url_when_catalogue_name_drifted(settings):
    settings.SPINTA_SERVER_URL = "https://get.data.gov.lt"
    namespace = "datasets/gov/lsd/statistika/imoniu_islaidos_aplinkos_tausojimui"
    distribution = _mock_distribution_with_models(f"{namespace}/S1R023_M8010502_1")
    distribution.download_url = f"https://get.data.gov.lt/{namespace}/:ns"

    responses = {
        f"{namespace}/S1R023_M8010502_1": {"errors": [{"code": "ModelNotFound"}]},
        f"{namespace}/:ns": {
            "_data": [
                {"name": f"{namespace}/S1R023M80105024"},
                {"name": f"{namespace}/archyvas/:ns"},
            ]
        },
        f"{namespace}/S1R023M80105024": {"_data": [{"_created": "2025-08-27T13:14:47.917469"}]},
    }

    with patch("vitrina.resources.tasks.get_data_from_spinta") as mock_get:
        mock_get.side_effect = lambda name, *a, **kw: responses[name]
        result = _fetch_spinta_last_modified(distribution)

    assert result.isoformat().startswith("2025-08-27T13:14:47")


def test_fetch_uses_model_from_distribution_url(settings):
    settings.SPINTA_SERVER_URL = "https://get.data.gov.lt"
    distribution = _mock_distribution_with_models("datasets/gov/ns/OldName")
    distribution.download_url = "https://get.data.gov.lt/datasets/gov/ns/NewName"

    responses = {
        "datasets/gov/ns/OldName": {"errors": [{"code": "ModelNotFound"}]},
        "datasets/gov/ns/NewName": {"_data": [{"_created": "2026-05-14T06:12:15"}]},
    }

    with patch("vitrina.resources.tasks.get_data_from_spinta") as mock_get:
        mock_get.side_effect = lambda name, *a, **kw: responses[name]
        result = _fetch_spinta_last_modified(distribution)

    assert result.isoformat().startswith("2026-05-14T06:12:15")


def test_fetch_returns_none_for_empty_namespace_from_distribution_url(settings):
    settings.SPINTA_SERVER_URL = "https://get.data.gov.lt"
    distribution = _mock_distribution_with_models("datasets/gov/ns/OtherDistributionModel")
    distribution.download_url = "https://get.data.gov.lt/datasets/gov/ns/empty/:ns"

    responses = {
        "datasets/gov/ns/empty/:ns": {"_data": []},
        "datasets/gov/ns/OtherDistributionModel": {"_data": [{"_created": "2026-05-14T06:12:15"}]},
    }

    with patch("vitrina.resources.tasks.get_data_from_spinta") as mock_get:
        mock_get.side_effect = lambda name, *a, **kw: responses[name]
        result = _fetch_spinta_last_modified(distribution)

    assert result is None


def test_fetch_uses_catalogue_models_when_distribution_url_is_on_another_host(settings):
    settings.SPINTA_SERVER_URL = "https://get.data.gov.lt"
    distribution = _mock_distribution_with_models("datasets/gov/ns/CatalogueModel")
    distribution.download_url = "https://example.com/datasets/gov/ns/OtherModel"

    responses = {
        "datasets/gov/ns/CatalogueModel": {"_data": [{"_created": "2026-05-14T06:12:15"}]},
    }

    with patch("vitrina.resources.tasks.get_data_from_spinta") as mock_get:
        mock_get.side_effect = lambda name, *a, **kw: responses[name]
        result = _fetch_spinta_last_modified(distribution)

    assert result.isoformat().startswith("2026-05-14T06:12:15")


def test_fetch_uses_model_from_distribution_url_outside_datasets(settings):
    settings.SPINTA_SERVER_URL = "https://get.data.gov.lt"
    distribution = _mock_distribution_with_models("gov/vmi/ja_nepriemokos/OldName")
    distribution.download_url = "https://get.data.gov.lt/gov/vmi/ja_nepriemokos/NepriemokosSuma"

    responses = {
        "gov/vmi/ja_nepriemokos/OldName": {"errors": [{"code": "ModelNotFound"}]},
        "gov/vmi/ja_nepriemokos/NepriemokosSuma": {"_data": [{"_created": "2026-05-14T06:12:15"}]},
    }

    with patch("vitrina.resources.tasks.get_data_from_spinta") as mock_get:
        mock_get.side_effect = lambda name, *a, **kw: responses[name]
        result = _fetch_spinta_last_modified(distribution)

    assert result.isoformat().startswith("2026-05-14T06:12:15")
