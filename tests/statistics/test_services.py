from unittest.mock import Mock, patch

from django.http import JsonResponse
from django.test import RequestFactory
from django.urls import reverse

from vitrina.views import get_chart_data_for_route


def test_get_chart_data_for_route_adds_json_format(rf: RequestFactory):
    request = rf.get("/")
    response = JsonResponse({"datasets": [{"label": "Test", "data": []}]})

    with patch("vitrina.statistics.services.resolve") as mocked_resolve:
        mocked_resolve.return_value = Mock(
            func=Mock(return_value=response),
            args=(),
            kwargs={},
        )

        result = get_chart_data_for_route(request, reverse("dataset-stats-status"))

    assert result == {"datasets": [{"label": "Test", "data": []}]}
    stats_request = mocked_resolve.return_value.func.call_args.args[0]
    assert stats_request.GET["format"] == "json"


def test_get_chart_data_for_route_preserves_query_parameters(rf: RequestFactory):
    request = rf.get("/")
    url = reverse("dataset-stats-status") + "?selected_facets=status_exact:HAS_DATA&indicator=dataset-count"
    response = JsonResponse({"datasets": []})

    with patch("vitrina.statistics.services.resolve") as mocked_resolve:
        mocked_resolve.return_value = Mock(
            func=Mock(return_value=response),
            args=(),
            kwargs={},
        )

        get_chart_data_for_route(request, url)

    stats_request = mocked_resolve.return_value.func.call_args.args[0]
    assert stats_request.GET["selected_facets"] == "status_exact:HAS_DATA"
    assert stats_request.GET["indicator"] == "dataset-count"
    assert stats_request.GET["format"] == "json"


def test_get_chart_data_for_route_returns_datasets(rf: RequestFactory):
    request = rf.get("/")
    expected_data = [{"label": "Test", "data": []}]
    response = JsonResponse({"datasets": expected_data})

    with patch("vitrina.statistics.services.resolve") as mocked_resolve:
        mocked_resolve.return_value = Mock(
            func=Mock(return_value=response),
            args=(),
            kwargs={},
        )

        result = get_chart_data_for_route(request, reverse("dataset-stats-status"))

    assert result == {"datasets": expected_data}


def test_get_chart_data_for_route_returns_user_stats_data(rf: RequestFactory):
    request = rf.get("/")
    expected_data = {"labels": ["2026-01"], "datasets": []}
    response = JsonResponse({"data": expected_data})

    with patch("vitrina.statistics.services.resolve") as mocked_resolve:
        mocked_resolve.return_value = Mock(
            func=Mock(return_value=response),
            args=(),
            kwargs={},
        )

        result = get_chart_data_for_route(request, reverse("users-stats-graph"))

    assert result == expected_data


def test_get_chart_data_for_route_returns_empty_dict_on_failure(rf: RequestFactory):
    request = rf.get("/")

    response = JsonResponse({"error": "Internal server error"}, status=500)

    with patch("vitrina.statistics.services.resolve") as mocked_resolve:
        mocked_resolve.return_value = Mock(
            func=Mock(return_value=response),
            args=(),
            kwargs={},
        )

        result = get_chart_data_for_route(request, reverse("dataset-stats-status"))

    assert result == {}


def test_get_chart_data_for_route_uses_correct_path(rf: RequestFactory):
    request = rf.get("/")
    url = reverse("dataset-stats-status") + "?indicator=dataset-count"
    response = JsonResponse({"datasets": []})

    with patch("vitrina.statistics.services.resolve") as mocked_resolve:
        mocked_resolve.return_value = Mock(
            func=Mock(return_value=response),
            args=(),
            kwargs={},
        )

        get_chart_data_for_route(request, url)

    mocked_resolve.assert_called_once_with(reverse("dataset-stats-status"))

    stats_request = mocked_resolve.return_value.func.call_args.args[0]
    assert stats_request.path == reverse("dataset-stats-status")
    assert stats_request.path_info == reverse("dataset-stats-status")
