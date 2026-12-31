import logging
import time
from datetime import datetime
from urllib.parse import urlparse

import reversion
from celery import shared_task
from django.conf import settings
from rest_framework import serializers

from vitrina.structure.services import get_data_from_spinta
from vitrina.resources.models import DatasetDistribution, FormatName

logger = logging.getLogger(__name__)

BATCH_SIZE = 10
BATCH_DELAY_SECONDS = 2


class SpintaChangeSerializer(serializers.Serializer):
    _created = serializers.DateTimeField()


@shared_task
def update_spinta_distribution_dates() -> None:
    distributions = [
        distribution
        for distribution in DatasetDistribution.objects.filter(
            format__extension__in=(FormatName.API, FormatName.UAPI)
        ).select_related("dataset", "format")
        if distribution.is_spinta
    ]
    logger.info("Checking %d SPINTA distributions for data updates.", len(distributions))

    updated = 0
    for i, distribution in enumerate(distributions):
        if i > 0 and i % BATCH_SIZE == 0:
            time.sleep(BATCH_DELAY_SECONDS)

        try:
            spinta_modified = _fetch_spinta_last_modified(distribution)
            if spinta_modified and (
                not distribution.data_last_updated or spinta_modified > distribution.data_last_updated
            ):
                distribution.data_last_updated = spinta_modified
                with reversion.create_revision():
                    distribution.save(update_fields=["data_last_updated"])
                    reversion.set_comment("Updated data_last_updated from SPINTA")
                updated += 1
        except Exception:
            logger.exception("Failed to check SPINTA data for distribution %d", distribution.pk)

    logger.info("Updated data_last_updated for %d distributions.", updated)


def _fetch_spinta_last_modified(distribution: DatasetDistribution) -> datetime | None:
    if not distribution.dataset:
        logger.debug("Distribution %d has no dataset, skipping.", distribution.pk)
        return None

    model_names = _model_names_from_url(distribution.download_url)
    if model_names is None:
        model_names = [model.full_name for model in distribution.dataset.model_set.all()]
    if not model_names:
        logger.debug("Distribution %d has no SPINTA models, skipping.", distribution.pk)
        return None

    latest: datetime | None = None
    for model_name in model_names:
        latest_model_datetime = _fetch_model_last_modified(model_name, distribution.pk)
        if latest_model_datetime and (latest is None or latest_model_datetime > latest):
            latest = latest_model_datetime
    return latest


def _model_names_from_url(url: str | None) -> list[str] | None:
    parsed_url = urlparse(url or "")
    path = parsed_url.path.strip("/").removesuffix("/:ns")
    if not path or parsed_url.netloc != urlparse(settings.SPINTA_SERVER_URL).netloc:
        return None
    if path.rsplit("/", 1)[-1][:1].isupper():
        return [path]
    data = get_data_from_spinta(f"{path}/:ns", timeout=15)
    if "errors" in data:
        return None
    return [item["name"] for item in data.get("_data", []) if not item["name"].endswith("/:ns")]


def _fetch_model_last_modified(model_full_name: str, distribution_pk: int) -> datetime | None:
    data = get_data_from_spinta(model_full_name, ":changes/-1", timeout=15)

    if not data:
        return None

    if "errors" in data:
        logger.warning(
            "SPINTA returned errors for distribution %d model %s: %s",
            distribution_pk,
            model_full_name,
            data["errors"],
        )
        return None

    items = data.get("_data", [])
    if not items:
        logger.debug(
            "Distribution %d model %s SPINTA response has no _data items, skipping.",
            distribution_pk,
            model_full_name,
        )
        return None

    serializer = SpintaChangeSerializer(data=items[0])
    if not serializer.is_valid():
        logger.warning(
            "Invalid SPINTA change entry for distribution %d model %s: %s",
            distribution_pk,
            model_full_name,
            serializer.errors,
        )
        return None

    return serializer.validated_data["_created"]
