"""The structure pages read no `Metadata` row (spec 6.9, D-083): with the rows deleted, each page renders the same text."""

from __future__ import annotations

import re

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.test_dataset_header import _csv, _name
from tests.structure.test_golden_export import _import as _import_golden
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.test_model_scope_element import _scope, _scoped
from tests.structure.test_param_element import _resource_with_param
from vitrina.resources.models import DatasetDistribution
from vitrina.structure import element_reads
from vitrina.structure.services import _to_relative_model_name
from vitrina.structure.models import Metadata, ModelElement, ModelScopeElement, PropertyElement, Version, VersionElement
from vitrina.users.factories import UserFactory

# The fixture file and the dataset name its CSV gives (test_golden_export.py).
GOLDEN = [
    ("models_properties_enums", "datasets/gov/golden/basic"),
    ("base_model", "datasets/gov/golden/base"),
    ("prepare_and_comment", "datasets/gov/golden/prepare"),
    ("dotted_properties", "datasets/gov/golden/dotted"),
]


def _names(version: Version, model, dataset) -> list[tuple[str, str]]:
    """The (parent name, name) of each current element row of `model` in `version`, as the URLs name them."""
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(model), current_id__isnull=False
    )
    parents = dict(VersionElement.objects.filter(version=version).values_list("uuid", "name"))
    return [
        (_to_relative_model_name(parents.get(row.parent_uuid, ""), dataset), _to_relative_model_name(row.name, dataset))
        for row in rows.order_by("pk")
    ]


def _pages(dataset, version: Version) -> list[str]:
    """Every structure page of the version: the dataset, its models, properties, scopes, resources and params."""
    pages = [reverse("dataset-structure", args=[dataset.pk, version.pk])]
    pages += [
        reverse("model-structure", args=[dataset.pk, version.pk, name])
        for _, name in _names(version, ModelElement, dataset)
    ]
    pages += [
        reverse("property-structure", args=[dataset.pk, version.pk, model, name])
        for model, name in _names(version, PropertyElement, dataset)
        if model
    ]
    pages += [
        reverse("model-scope-detail", args=[dataset.pk, version.pk, model, name])
        for model, name in _names(version, ModelScopeElement, dataset)
        if model
    ]
    for resource in DatasetDistribution.objects.filter(dataset=dataset, metadata_version=version).exclude(
        element_uuid=""
    ):
        pages.append(reverse("resource-detail", args=[dataset.pk, version.pk, resource.pk]))
        row = element_reads.element_of(version, resource.element_uuid)
        pages += [
            reverse("param-update", args=[dataset.pk, version.pk, row.name, param.name])
            for param in element_reads.param_elements(version, resource.element_uuid)
        ]
    return pages


def _normal(html: str) -> str:
    html = re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', "", html)
    html = re.sub(r'nonce="[^"]*"', "", html)
    return re.sub(r"\s+", " ", html).strip()


def _render(app: DjangoTestApp, urls: list[str]) -> tuple[list[str], list[str]]:
    """The normalised text of each page, and the SQL that reads the `metadata` table while the pages render."""
    with CaptureQueriesContext(connection) as queries:
        texts = [_normal(app.get(url).text) for url in urls]
    reads = [query["sql"] for query in queries.captured_queries if '"metadata"' in query["sql"]]
    return texts, reads


def _assert_same_without_metadata(app: DjangoTestApp, dataset, version: Version) -> None:
    urls = _pages(dataset, version)
    assert len(urls) > 1
    with_rows, _ = _render(app, urls)
    Metadata.objects.all().delete()

    without_rows, reads = _render(app, urls)

    assert without_rows == with_rows
    assert reads == []


@pytest.mark.parametrize(("fixture", "dataset_name"), GOLDEN)
@pytest.mark.django_db
def test_golden_structure_pages_render_the_same_text_with_no_metadata_row(
    app: DjangoTestApp, fixture: str, dataset_name
):
    app.set_user(UserFactory(is_staff=True))
    dataset, version = _import_golden(fixture, dataset_name, "Golden", "Golden description")

    _assert_same_without_metadata(app, dataset, version)


@pytest.mark.django_db
def test_scope_and_param_pages_render_the_same_text_with_no_metadata_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("pages-scope-param")
    rows = [
        *_scoped("Person", _scope("ids"), title="Asmuo"),
        *_resource_with_param("case", "result", {"prepare": '"ONE"'}),
    ]
    dataset = _dataset(slug)
    version = _import(dataset, _csv(slug, rows=rows))

    _assert_same_without_metadata(app, dataset, version)
