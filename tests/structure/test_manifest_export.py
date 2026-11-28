"""Baseline of the OpenAPI export of each golden fixture, before it reads the Manifest (task 11, spec 6.8).

Set UPDATE_GOLDEN=1 to rewrite the goldens; they must not change when the export moves to the Manifest.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.test_golden_export import GOLDEN_DIR, _create_structure, _seeded_uuids  # noqa: F401
from vitrina.datasets.models import Dataset
from vitrina.orgs.factories import RepresentativeFactory
from vitrina.structure.manifest_build import build_manifest

OPENAPI_DIR = GOLDEN_DIR / "openapi"

# The valid golden fixtures, each as the dataset of its own (cross_dataset_consumer needs its provider first).
OPENAPI_CASES = [
    ("models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description"),
    ("base_model", "datasets/gov/golden/base", "Base", "Base description"),
    ("prepare_and_comment", "datasets/gov/golden/prepare", "Prepare", "Prepare description"),
    ("dotted_properties", "datasets/gov/golden/dotted", "Dotted", "Dotted description"),
    ("resource_params", "datasets/gov/golden/params", "Params", "Params description"),
    ("uapi_data_service", "datasets/gov/golden/service", "Service", "Service description"),
    pytest.param(
        "cross_dataset_consumer",
        "datasets/gov/golden/consumer",
        "Consumer",
        "Consumer description",
        marks=pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)"),
    ),
]


def _as_representative(app: DjangoTestApp, dataset: Dataset) -> None:
    ct = ContentType.objects.get_for_model(dataset)
    representative = RepresentativeFactory(content_type=ct, object_id=dataset.pk)
    app.set_user(representative.user)


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "dataset_name", "title", "description"), OPENAPI_CASES)
def test_openapi_export_is_unchanged(app: DjangoTestApp, name, dataset_name, title, description):
    if name == "cross_dataset_consumer":
        _create_structure("cross_dataset_provider", "datasets/gov/golden/provider", "Provider", "Provider description")
    structure, version = _create_structure(name, dataset_name, title, description)
    build_manifest(version)
    _as_representative(app, structure.dataset)

    resp = app.get(reverse("dataset-structure-export-openapi", args=[structure.dataset.pk, version.pk]))

    path = OPENAPI_DIR / f"{name}.json"
    if os.environ.get("UPDATE_GOLDEN") == "1":
        OPENAPI_DIR.mkdir(exist_ok=True)
        path.write_bytes(resp.body)
    assert resp.status_code == 200
    assert resp.body == Path(path).read_bytes()
