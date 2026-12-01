import itertools
import json
import logging

import requests
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Count, F, Q

from vitrina.datasets.models import Dataset
from vitrina.projects.models import Project
from vitrina.requests.models import RequestObject
from vitrina.resources.models import DatasetDistribution
from vitrina.settings import SPINTA_SERVER_URL
from vitrina.statistics.models import DatasetStats
from vitrina.structure.element_reads import current_model_names, current_version_ids
from vitrina.structure.models import Model, ModelElement, Property, PropertyElement, VersionElement

logger = logging.getLogger(__name__)


def _update_stat_dict(stats, objects, stat_field):
    for obj in objects:
        if not obj["date"] or not obj["dataset_id"]:
            continue
        key = (obj["date"], obj["dataset_id"])
        if key in stats:
            stat_obj = stats[key]
        else:
            stat_obj, _ = DatasetStats.objects.get_or_create(created=obj["date"], dataset_id=obj["dataset_id"])
        setattr(stat_obj, stat_field, obj["count"])
        stats[key] = stat_obj
    return stats


def _get_distributions():
    return (
        DatasetDistribution.objects.annotate(date=F("created__date"))
        .values("date", "dataset_id")
        .annotate(count=Count("dataset"))
    )


def _get_projects():
    return (
        Project.objects.filter(datasets__pk__isnull=False)
        .annotate(date=F("created__date"), dataset_id=F("datasets__pk"))
        .values("date", "dataset_id")
        .annotate(count=Count("datasets", filter=~Q(deleted=True)))
    )


def _get_requests():
    dataset_requests = list(
        RequestObject.objects.filter(content_type=ContentType.objects.get_for_model(Dataset))
        .annotate(date=F("request__created__date"), dataset_id=F("object_id"))
        .values("date", "dataset_id")
        .annotate(count=Count("object_id"))
    )

    dataset_property_requests = list(
        Property.objects.filter(requests__isnull=False)
        .annotate(date=F("requests__request__created__date"), dataset_id=F("model__dataset__pk"))
        .values("date", "dataset_id")
        .annotate(count=Count("requests"))
    )

    dataset_model_requests = list(
        Model.objects.filter(requests__isnull=False)
        .annotate(date=F("requests__request__created__date"))
        .values("date", "dataset_id")
        .annotate(count=Count("requests"))
    )

    dataset_requests.extend(dataset_model_requests)
    dataset_requests.extend(dataset_property_requests)
    dataset_requests = sorted(dataset_requests, key=lambda obj: (obj["date"], obj["dataset_id"]))

    dataset_requests_joined = []
    for (date, dataset_id), group in itertools.groupby(dataset_requests, lambda obj: (obj["date"], obj["dataset_id"])):
        dataset_requests_joined.append(
            {
                "date": date,
                "dataset_id": dataset_id,
                "count": sum([x["count"] for x in group]),
            }
        )
    return dataset_requests_joined


def _get_element_counts(element_model):
    """The rows of `element_model` in the current version of each dataset (D-030), by the day their origin was created.

    The element rows have no creation date, so the date is `origin.created` (D-037).
    """
    current = list(current_version_ids(Dataset.objects.values("pk")).values())
    return (
        VersionElement.objects.filter(
            version_id__in=current,
            element_type=ContentType.objects.get_for_model(element_model),
            current_id__isnull=False,
        )
        .annotate(date=F("origin__created__date"), dataset_id=F("version__dataset_id"))
        .values("date", "dataset_id")
        .annotate(count=Count("pk"))
    )


def _get_models():
    return _get_element_counts(ModelElement)


def _get_properties():
    return _get_element_counts(PropertyElement)


def _fetch_object_count(model):
    """Return the object count for a model, or None if the Spinta request failed."""
    url = f"{SPINTA_SERVER_URL}/{model}?count()"
    try:
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        data = json.loads(response.content).get("_data")
    except (requests.RequestException, json.JSONDecodeError):
        logger.warning("Failed to retrieve object count for model: %s", model)
        return None
    if not data:
        logger.warning("Unexpected object count response (no _data) for model: %s", model)
        return None
    return data[0].get("count()", 0) or 0


def _update_dataset_maturity_level_and_object_count_stats(stats, published_datasets):
    for dataset in published_datasets:
        object_count = 0
        fetch_failed = False
        for model_name in current_model_names([dataset.pk]):
            count = _fetch_object_count(model_name)
            if count is None:
                fetch_failed = True
            else:
                object_count += count
        maturity_level = dataset.get_level() or None

        key = (dataset.published.date(), dataset.pk)
        if key in stats:
            stat_obj = stats[key]
        else:
            stat_obj, _ = DatasetStats.objects.get_or_create(created=dataset.published.date(), dataset_id=dataset.pk)
        # don't overwrite a known object_count with a partial total when a
        # Spinta count() request failed for one of the dataset's models
        if not fetch_failed:
            stat_obj.object_count = object_count
        stat_obj.maturity_level = maturity_level
        stats[key] = stat_obj
    return stats


def build_dataset_stats():
    stats = {}

    published_datasets = Dataset.objects.filter(published__isnull=False).prefetch_related("metadata")

    with transaction.atomic():
        stats = _update_dataset_maturity_level_and_object_count_stats(stats, published_datasets)
        # The model and field counts are recomputed from the rows of the current versions, so the stored values of the
        # earlier run go first (D-037): a count of a date that no row has any more is zero.
        DatasetStats.objects.update(model_count=None, field_count=None)
        for stat_obj in stats.values():
            stat_obj.model_count = None
            stat_obj.field_count = None
        stats = _update_stat_dict(stats, _get_distributions(), "distribution_count")
        stats = _update_stat_dict(stats, _get_projects(), "project_count")
        stats = _update_stat_dict(stats, _get_requests(), "request_count")
        stats = _update_stat_dict(stats, _get_models(), "model_count")
        stats = _update_stat_dict(stats, _get_properties(), "field_count")

        DatasetStats.objects.bulk_update(
            stats.values(),
            fields=[
                "object_count",
                "field_count",
                "model_count",
                "distribution_count",
                "request_count",
                "project_count",
                "maturity_level",
            ],
        )
    logger.info("Updated dataset stats for %d (date, dataset) pairs", len(stats))
