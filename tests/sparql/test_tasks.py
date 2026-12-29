import pytest
import requests
from django.contrib.sites.models import Site

from vitrina.datasets.models import Dataset
from vitrina.orgs.factories import OrganizationFactory
from vitrina.api.helpers import cached_edp_feed
from vitrina.sparql.tasks import build_rdf_feeds

FUSEKI_URL = "http://fuseki:3030/katalogas"
COMPACT_URL = "http://fuseki:3030/$/compact/katalogas"


def create_dataset(title: str, access_rights: str) -> Dataset:
    return Dataset.objects.create(
        title=title,
        access_rights=access_rights,
        status=Dataset.HAS_DATA,
        is_public=True,
        organization=OrganizationFactory(),
    )


@pytest.mark.django_db
def test_sync_replaces_the_default_graph_with_public_datasets_only(settings, requests_mock):
    settings.FUSEKI_URL = FUSEKI_URL
    create_dataset("Viešas rinkinys", Dataset.PUBLIC)
    create_dataset("Riboto naudojimo rinkinys", Dataset.RESTRICTED)
    graph_put = requests_mock.put(f"{FUSEKI_URL}/data")
    requests_mock.post(COMPACT_URL)

    build_rdf_feeds()

    request = graph_put.last_request
    assert request.method == "PUT"
    assert request.url == f"{FUSEKI_URL}/data?default"
    assert request.headers["Content-Type"] == "application/rdf+xml; charset=utf-8"
    body = request.body.decode()
    assert body.startswith("<?xml")
    assert f'xml:base="https://{Site.objects.get_current().domain}"' in body
    assert "Viešas rinkinys" in body
    assert "Riboto naudojimo rinkinys" not in body


@pytest.mark.django_db
def test_sync_fails_when_fuseki_rejects_the_graph(settings, requests_mock):
    settings.FUSEKI_URL = FUSEKI_URL
    requests_mock.put(f"{FUSEKI_URL}/data", status_code=500)

    with pytest.raises(requests.HTTPError):
        build_rdf_feeds()


@pytest.mark.django_db
def test_sync_compacts_the_database_after_the_put(settings, requests_mock):
    settings.FUSEKI_URL = FUSEKI_URL
    settings.FUSEKI_ADMIN_PASSWORD = "secret"
    requests_mock.put(f"{FUSEKI_URL}/data")
    requests_mock.post(COMPACT_URL)

    build_rdf_feeds()

    put, compact = requests_mock.request_history
    assert put.method == "PUT"
    assert compact.method == "POST"
    assert compact.url == f"{COMPACT_URL}?deleteOld=true"
    assert compact.headers["Authorization"] == requests.auth._basic_auth_str("admin", "secret")


@pytest.mark.django_db
def test_sync_fails_when_fuseki_rejects_the_compaction(settings, requests_mock):
    settings.FUSEKI_URL = FUSEKI_URL
    requests_mock.put(f"{FUSEKI_URL}/data")
    requests_mock.post(COMPACT_URL, status_code=401)

    with pytest.raises(requests.HTTPError):
        build_rdf_feeds()


@pytest.mark.django_db
def test_build_skips_fuseki_without_fuseki_url(settings, requests_mock):
    settings.FUSEKI_URL = ""

    build_rdf_feeds()

    assert not requests_mock.called


@pytest.mark.django_db
def test_build_caches_both_edp_feeds(settings):
    settings.FUSEKI_URL = ""
    create_dataset("Viešas rinkinys", Dataset.PUBLIC)
    create_dataset("Riboto naudojimo rinkinys", Dataset.RESTRICTED)

    build_rdf_feeds()

    public = cached_edp_feed("public").decode()
    restricted = cached_edp_feed("restricted").decode()
    assert public.startswith("<?xml")
    assert f'xml:base="https://{Site.objects.get_current().domain}"' in public
    assert "Viešas rinkinys" in public
    assert "Riboto naudojimo rinkinys" not in public
    assert "Riboto naudojimo rinkinys" in restricted
    assert "Viešas rinkinys" not in restricted


@pytest.mark.django_db
def test_build_caches_the_feeds_when_fuseki_fails(settings, requests_mock):
    settings.FUSEKI_URL = FUSEKI_URL
    create_dataset("Viešas rinkinys", Dataset.PUBLIC)
    requests_mock.put(f"{FUSEKI_URL}/data", status_code=500)

    with pytest.raises(requests.HTTPError):
        build_rdf_feeds()

    assert "Viešas rinkinys" in cached_edp_feed("public").decode()


@pytest.mark.django_db
def test_build_is_scheduled_every_ten_minutes():
    from django_celery_beat.models import PeriodicTask

    task = PeriodicTask.objects.get(task="vitrina.sparql.tasks.build_rdf_feeds")

    assert task.enabled
    assert (task.interval.every, task.interval.period) == (10, "minutes")
