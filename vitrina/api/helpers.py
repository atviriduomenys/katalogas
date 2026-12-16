import re
from typing import Optional

from django.contrib.sites.models import Site
from django.core.cache import cache
from django.db.models import Prefetch, QuerySet
from django.http import HttpRequest, HttpResponse
from django.template.loader import render_to_string

from vitrina.datasets.models import (
    Attribution,
    Dataset,
    DatasetAttribution,
    DatasetGroup,
    DatasetGroupCategoryUri,
    DatasetRelation,
    Relation,
)
from vitrina.datasets.services import DynamicResourceService
from vitrina.resources.models import DatasetDistribution as Distribution
from vitrina.resources.models import Format
from vitrina.resources.models import FormatName
from vitrina.classifiers.models import Category
from vitrina.classifiers.models import Frequency
from vitrina.classifiers.models import Licence
from vitrina.orgs.models import Organization
from vitrina.structure.models import Metadata, Model


DCAT_AP_RDF_TEMPLATE_NAME = "vitrina/api/edp/dcat_ap_rdf.html"

_URI_WHITESPACE_RE = re.compile(r"\s")


def _safe_uri(value: str | None) -> str | None:
    if not value:
        return None
    value = str(value).strip()
    if not value or _URI_WHITESPACE_RE.search(value):
        return None
    return value


def _get_org_for_rdf(org: Organization | None) -> dict | None:
    if org is None:
        return None
    return {
        "title": org.title,
        "email": _safe_uri(org.email),
        "website": _safe_uri(org.website),
    }


def get_datasets_for_rdf(qs, only_link_rendered_datasets: bool = False):
    rendered_dataset_ids = set(qs.values_list("pk", flat=True)) if only_link_rendered_datasets else None
    root_categories = {category.path: category for category in Category.get_root_nodes()}
    datasets = (
        qs.select_related("organization", "frequency", "subclass", "contact", "publisher", "endpoint_type", "agent")
        .prefetch_related("category")
        .prefetch_related(
            Prefetch(
                "category__datasetgroupcategoryuri_set",
                queryset=DatasetGroupCategoryUri.objects.filter(group__name=DatasetGroup.HVD).order_by("pk"),
                to_attr="hvd_uris",
            )
        )
        .prefetch_related("translations")
        .prefetch_related("tags")
        # Without ORDER BY Postgres gives no stable order, so the XML would change between runs.
        .prefetch_related(
            Prefetch(
                "datasetdistribution_set",
                queryset=Distribution.objects.select_related(
                    "format",
                    "licence",
                    "file",
                    "data_service",
                    "compression_format",
                    "packaging_format",
                    "metadata_version",
                )
                .prefetch_related("translations")
                .order_by("pk"),
            )
        )
        .prefetch_related(
            Prefetch(
                "model_set",
                queryset=Model.objects.prefetch_related(Prefetch("metadata", queryset=Metadata.objects.order_by("pk"))),
            )
        )
        .prefetch_related(
            Prefetch(
                "datasetattribution_set",
                queryset=DatasetAttribution.objects.filter(
                    organization__isnull=False, attribution__name=Attribution.CREATOR
                ).select_related("organization"),
                to_attr="creator_attributions",
            )
        )
        .prefetch_related(
            Prefetch(
                "related_datasets",
                queryset=DatasetRelation.objects.filter(relation__name=Relation.SERVICE).select_related("dataset"),
                to_attr="service_relations",
            )
        )
        .prefetch_related("endpoint_description")
        .order_by("published", "pk")
    )
    for dataset in datasets:
        distributions = []
        if not dataset.service:
            distributions = [
                distribution
                for dist in dataset.datasetdistribution_set.all()
                if (distribution := _get_distribution(dataset, dist)) is not None
            ]

            if dataset.is_part_of_dataservice():
                dataset_resources = DynamicResourceService(dataset, None)
                dynamic_distributions = dataset_resources.generate_resources(is_for_rdf_export=True)
                distributions.extend(_sanitize_dynamic_distribution(d) for d in dynamic_distributions)

        creators = {a.organization.pk: a.organization for a in dataset.creator_attributions}
        yield {
            "uri": dataset.get_absolute_url(),
            "translations": (
                {
                    "lang": t.language_code,
                    "title": t.title,
                    "description": t.description,
                }
                for t in sorted(dataset.translations.all(), key=lambda t: t.language_code)
            ),
            "categories": _get_categories(dataset, root_categories),
            "hvd_categories": [_get_hvd_category(c) for c in dataset.category.all() if c.hvd_uris]
            if dataset.is_hvd
            else [],
            "keywords": [k.name for k in dataset.tags.all()],
            "published": dataset.published,
            "modified": dataset.modified,
            "organization": _get_org_for_rdf(dataset.organization),
            "creators": [_get_org_for_rdf(o) for o in sorted(creators.values(), key=lambda o: o.path)],
            "frequency": _get_frequency(dataset.frequency),
            "distributions": distributions,
            "contact": _safe_uri(_get_contact_email(dataset)),
            "landing_page": _safe_uri(dataset.landing_page),
            "service": dataset.service,
            "endpoint_url": _safe_uri(dataset.endpoint_url),
            "endpoint_type": _get_format(dataset.endpoint_type),
            "endpoint_description": [uri for url in dataset.get_endpoint_descriptions() if (uri := _safe_uri(url))],
            "related_datasets": (
                _get_rel_dataset(relation)
                for relation in dataset.service_relations
                if rendered_dataset_ids is None or relation.dataset_id in rendered_dataset_ids
            ),
            "access_rights": dataset.access_rights,
            "subclass": dataset.subclass,
            "is_hvd": dataset.is_hvd,
        }


def _encode_xml_control_chars(content: str) -> str:
    return content.replace("\t", "&#x9;")


def render_rdf(
    datasets: QuerySet[Dataset],
    only_link_rendered_datasets: bool = False,
    request: HttpRequest | None = None,
    context: dict | None = None,
) -> str:
    content = render_to_string(
        DCAT_AP_RDF_TEMPLATE_NAME,
        {
            "datasets": get_datasets_for_rdf(datasets, only_link_rendered_datasets=only_link_rendered_datasets),
            **(context or {}),
        },
        request=request,
    )
    return _encode_xml_control_chars(content).lstrip()


def render_rdf_response(
    request: HttpRequest, datasets: QuerySet[Dataset], only_link_rendered_datasets: bool = False
) -> HttpResponse:
    content = render_rdf(datasets, only_link_rendered_datasets=only_link_rendered_datasets, request=request)
    return HttpResponse(content, content_type="application/rdf+xml")


EDP_FEEDS = {
    "public": Dataset.edp_public,
    "restricted": Dataset.edp_restricted,
}


def build_edp_feed(feed: str) -> bytes:
    content = render_rdf(
        EDP_FEEDS[feed].all(),
        only_link_rendered_datasets=True,
        context={"current_domain_full": f"https://{Site.objects.get_current().domain}"},
    ).encode()
    cache.set(f"edp-rdf-feed:{feed}", content, timeout=None)
    return content


def cached_edp_feed(feed: str) -> bytes | None:
    return cache.get(f"edp-rdf-feed:{feed}")


def edp_feed_response(request: HttpRequest, feed: str) -> HttpResponse:
    content = cached_edp_feed(feed)
    if content is None:
        return render_rdf_response(request, EDP_FEEDS[feed].all(), only_link_rendered_datasets=True)
    return HttpResponse(content, content_type="application/rdf+xml")


def _get_distribution(dataset: Dataset, dist: Distribution):
    dist_type = None
    if dist.format:
        if dist.format.extension in (FormatName.API, FormatName.UAPI):
            if dataset.model_set.all():
                return None
            dist_type = "WEB_SERVICE"
        else:
            dist_type = "DOWNLOADABLE_FILE"
        dist_type = "http://publications.europa.eu/" + "resource/authority/distribution-type/" + dist_type

    return {
        "uri": dist.get_absolute_url(),
        "type": dist_type,
        "translations": [
            {
                "lang": "lt",
                "title": dist.title,
                "description": dist.description,
            },
        ],
        "download_url": _safe_uri(dist.get_download_url()),
        "access_url": _safe_uri(dist.get_access_url()),
        "access_service": _safe_uri(dist.data_service.get_absolute_url()) if dist.data_service else None,
        "licence": _get_licence(dist.licence),
        "conditions": dist.conditions or "",
        "format": _get_format(dist.format),
        "compression_format": _get_format(dist.compression_format),
        "packaging_format": _get_format(dist.packaging_format),
        "media_type": _get_media_type(dist.format),
        "created": dist.created,
        "modified": dist.modified,
        "data_last_updated": dist.data_last_updated,
        "is_hvd": dist.is_hvd,
        "issued": dist.issued,
    }


def _get_categories(dataset: Dataset, root_categories: dict[str, Category]):
    categories = []

    for c in dataset.category.all():
        root_category = root_categories[c.path[: Category.steplen]]
        if root_category not in categories:
            categories.append(root_category)

    return [_get_category(c) for c in categories]


def _get_category(category: Category):
    return {
        "uri": _safe_uri(category.uri),
        "translations": [
            {
                "lang": "lt",
                "title": category.title,
            },
        ],
    }


def _get_hvd_category(category: Category):
    return {
        "uri": _safe_uri(category.hvd_uris[0].uri),
        "translations": [
            {
                "lang": "lt",
                "title": category.title,
            },
        ],
    }


def _get_rel_dataset(relation: DatasetRelation):
    return {
        "uri": relation.dataset.get_absolute_url(),
    }


def _get_frequency(frequency: Optional[Frequency]):
    if not frequency:
        return

    return {
        "uri": _safe_uri(frequency.uri),
        "translations": [
            {
                "lang": "lt",
                "title": frequency.title,
            },
            {
                "lang": "en",
                "title": frequency.title_en,
            },
        ],
    }


def _get_licence(licence: Optional[Licence]):
    if licence and (uri := _safe_uri(licence.url)):
        return {"uri": uri}


def _get_format(format: Optional[Format]):
    if format and (uri := _safe_uri(format.uri)):
        return {"uri": uri}


def _get_media_type(format: Optional[Format]):
    if format and (uri := _safe_uri(format.media_type_uri)):
        return {"uri": uri}


def _sanitize_dynamic_distribution(dist: dict) -> dict:
    cleaned = dict(dist)
    for key in ("download_url", "access_url", "access_service"):
        if key in cleaned:
            cleaned[key] = _safe_uri(cleaned[key])
    for key in ("licence", "format", "media_type", "compression_format", "packaging_format"):
        nested = cleaned.get(key)
        if nested and (uri := _safe_uri(nested.get("uri"))):
            cleaned[key] = {**nested, "uri": uri}
        elif nested is not None:
            cleaned[key] = None
    return cleaned


def _get_contact_email(dataset: Dataset) -> str:
    if dataset.contact and (email := dataset.contact.get_email()):
        return email

    if dataset.publisher and (email := dataset.publisher.email):
        return email

    if dataset.organization and (email := dataset.organization.email):
        return email

    return ""
