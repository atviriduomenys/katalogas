import requests
from celery import shared_task
from django.conf import settings

from vitrina.api.helpers import build_edp_feed


@shared_task
def build_rdf_feeds() -> None:
    build_edp_feed("restricted")
    public = build_edp_feed("public")
    if not settings.FUSEKI_URL:
        return
    response = requests.put(
        f"{settings.FUSEKI_URL}/data?default",
        data=public,
        headers={"Content-Type": "application/rdf+xml; charset=utf-8"},
        timeout=300,
    )
    response.raise_for_status()
    server_url, _, dataset_name = settings.FUSEKI_URL.rpartition("/")
    response = requests.post(
        f"{server_url}/$/compact/{dataset_name}?deleteOld=true",
        auth=("admin", settings.FUSEKI_ADMIN_PASSWORD),
        timeout=30,
    )
    response.raise_for_status()
