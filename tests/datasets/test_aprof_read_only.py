"""APROF resources are read-only, except re-import and translation of title and description (semantic-layer-aprof 4.1)."""

from pathlib import Path
from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp
from webtest import Upload

from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.orgs.factories import OrganizationFactory, WhitelistedCodeNameFactory
from vitrina.orgs.models import WhitelistedCodeName
from vitrina.structure.factories import VersionFactory, get_or_create_root_draft
from vitrina.structure.imports import run_structure_import
from vitrina.structure.models import (
    ModelElement,
    PrefixElement,
    PropertyElement,
    StructureImport,
    StructureImportState,
    VersionElement,
)
from vitrina.structure.tasks import build_manifest_task, run_structure_import_task
from vitrina.users.factories import UserFactory

VOCAB = Path(__file__).parent.parent / "structure" / "golden" / "vocab_locn.csv"
# The 25 `locn` property rows of the file. The other 6 property rows belong to the `dc` and `rdfs` blocks.
_LOCN_PROPERTIES = [
    "code[]",
    "level[]",
    "label[]",
    "locator_designator_designator[]",
    "locator_designator_type[]",
    "admin_unit[]",
    "has_locator_designator[]",
    "address_area[]",
    "address_id[]",
    "admin_unit_l1[]",
    "admin_unit_l2[]",
    "full_address[]",
    "locator_designator[]",
    "locator_name[]",
    "po_box[]",
    "post_code[]",
    "post_name[]",
    "thoroughfare[]",
    "coordinates[]",
    "crs[]",
    "geometry_type[]",
    "latitude[]",
    "longitude[]",
    "as_gml[]",
    "as_wkt[]",
]

pytestmark = pytest.mark.django_db


def _aprof(**kwargs) -> Dataset:
    kwargs.setdefault("organization", OrganizationFactory())
    kwargs.setdefault("is_public", False)
    kwargs.setdefault("metadata", f"{kwargs['organization'].name}/locn")
    return DatasetFactory(subclass=DCATResourceSubclass.objects.get(name=DCATResourceSubclass.APROF), **kwargs)


def test_legacy_edit_form_of_an_aprof_offers_only_the_title_and_description(app: DjangoTestApp):
    dataset = _aprof()
    app.set_user(UserFactory(is_superuser=True))

    form = app.get(reverse("dataset-change", kwargs={"pk": dataset.pk})).forms["dataset-form"]

    assert "title" in form.fields
    assert "description" in form.fields
    assert "name" not in form.fields
    assert "category" not in form.fields


def test_legacy_edit_of_an_aprof_saves_the_title_and_keeps_the_name(app: DjangoTestApp):
    dataset = _aprof()
    name = dataset.name
    app.set_user(UserFactory(is_superuser=True))

    form = app.get(reverse("dataset-change", kwargs={"pk": dataset.pk})).forms["dataset-form"]
    form["title"] = "Naujas pavadinimas"
    response = form.submit()

    dataset.refresh_from_db()
    assert response.status_code == 302
    assert dataset.title == "Naujas pavadinimas"
    assert dataset.name == name


def test_structure_model_create_is_refused_for_an_aprof(app: DjangoTestApp):
    dataset = _aprof()
    app.set_user(UserFactory(is_superuser=True))

    response = app.get(reverse("model-create-no-version", args=[dataset.pk]), expect_errors=True)

    assert response.status_code == 403


def test_structure_model_create_is_allowed_for_a_dataset(app: DjangoTestApp):
    dataset = DatasetFactory(organization=OrganizationFactory(), is_public=False)
    app.set_user(UserFactory(is_superuser=True))

    response = app.get(reverse("model-create-no-version", args=[dataset.pk]))

    assert response.status_code == 200


def test_structure_import_form_is_available_for_an_aprof(app: DjangoTestApp):
    dataset = _aprof()
    version = VersionFactory(dataset=dataset)
    app.set_user(UserFactory(is_superuser=True))

    response = app.get(reverse("dataset-structure-import", args=[dataset.pk, version.pk]))

    assert response.status_code == 200
    assert "dataset-structure-form" in response.forms


@pytest.mark.parametrize(
    "url_name",
    ["dataset-change", "model-create-no-version", "dataset-structure-import-no-version"],
)
def test_user_without_rights_cannot_open_an_aprof_edit_page(app: DjangoTestApp, url_name: str):
    dataset = _aprof()
    app.set_user(UserFactory())

    response = app.get(reverse(url_name, args=[dataset.pk]), expect_errors=True)

    assert response.status_code == 403


def _structure_page(app: DjangoTestApp, dataset: Dataset, version) -> str:
    return app.get(reverse("dataset-structure", args=[dataset.pk, version.pk])).text


def test_structure_page_of_an_aprof_draft_offers_import_and_export_to_a_superuser(app: DjangoTestApp):
    dataset = _aprof()
    version = VersionFactory(dataset=dataset)
    app.set_user(UserFactory(is_superuser=True))

    html = _structure_page(app, dataset, version)

    assert reverse("dataset-structure-import", args=[dataset.pk, version.pk]) in html
    assert reverse("dataset-structure-export", args=[dataset.pk, version.pk]) in html
    assert "Eksportuoti OpenAPI" in html


def test_structure_page_of_a_dataset_draft_offers_import_and_export_to_a_superuser(app: DjangoTestApp):
    dataset = DatasetFactory(organization=OrganizationFactory(), is_public=False)
    version = VersionFactory(dataset=dataset)
    app.set_user(UserFactory(is_superuser=True))

    html = _structure_page(app, dataset, version)

    assert reverse("dataset-structure-import", args=[dataset.pk, version.pk]) in html
    assert reverse("dataset-structure-export", args=[dataset.pk, version.pk]) in html


def test_structure_page_of_an_aprof_draft_hides_new_model(app: DjangoTestApp):
    dataset = _aprof()
    version = VersionFactory(dataset=dataset)
    app.set_user(UserFactory(is_superuser=True))

    html = _structure_page(app, dataset, version)

    assert reverse("model-create", args=[dataset.pk, version.pk]) not in html
    assert "Naujas modelis" not in html


def test_structure_page_of_an_aprof_draft_hides_import_and_export_from_a_user_without_rights(app: DjangoTestApp):
    dataset = _aprof(is_public=True)
    version = VersionFactory(dataset=dataset)
    app.set_user(UserFactory())

    html = _structure_page(app, dataset, version)

    assert reverse("dataset-structure-import", args=[dataset.pk, version.pk]) not in html
    assert reverse("dataset-structure-export", args=[dataset.pk, version.pk]) not in html


def _locn_draft() -> tuple[Dataset, object]:
    """An APROF `locn` whose organization has `locn` as a vocabulary prefix, with its root draft."""
    organization = OrganizationFactory()
    WhitelistedCodeNameFactory(organization=organization, code_name="locn", allowed_where=[WhitelistedCodeName.VOCAB])
    dataset = DatasetFactory(
        metadata="locn",
        organization=organization,
        subclass=DCATResourceSubclass.objects.get(name=DCATResourceSubclass.APROF),
        title={"en": "Title", "lt": "Title"},
        description={"en": "Description", "lt": "Description"},
    )
    return dataset, get_or_create_root_draft(dataset)


def test_structure_import_of_vocab_csv_writes_the_locn_block_when_its_job_runs(
    app: DjangoTestApp, django_capture_on_commit_callbacks
):
    dataset, draft = _locn_draft()
    app.set_user(UserFactory(is_superuser=True))
    form = app.get(reverse("dataset-structure-import", args=[dataset.pk, draft.pk])).forms["dataset-structure-form"]
    form["upstream_version"] = "2.1.1"
    form["file"] = Upload("vocab.csv", VOCAB.read_bytes())
    with (
        django_capture_on_commit_callbacks(execute=True),
        patch.object(run_structure_import_task, "apply_async"),
    ):
        form.submit()
    record = StructureImport.objects.get()

    with (
        django_capture_on_commit_callbacks(execute=True),
        patch.object(run_structure_import_task, "apply_async"),
        patch.object(build_manifest_task, "apply_async"),
    ):
        run_structure_import(record.pk, record.task_id)

    record.refresh_from_db()
    assert record.state == StructureImportState.DONE, record.error
    models = _names(draft, ModelElement)
    assert set(models) == {"locn/AdminUnit", "locn/LocatorDesignator", "locn/Address", "locn/Geometry"}
    assert sorted(_names(draft, PropertyElement)) == sorted(_LOCN_PROPERTIES)
    assert _names(draft, PrefixElement) == ["rdfs"]
    assert "dc/Location" not in _names(draft, ModelElement)


def test_structure_import_of_an_aprof_with_a_bad_suffix_creates_no_record(app: DjangoTestApp):
    dataset, draft = _locn_draft()
    app.set_user(UserFactory(is_superuser=True))
    form = app.get(reverse("dataset-structure-import", args=[dataset.pk, draft.pk])).forms["dataset-structure-form"]
    form["upstream_version"] = "2.1.1"
    form["file"] = Upload("vocab.json", VOCAB.read_bytes())

    response = form.submit()

    assert response.status_code == 200
    assert StructureImport.objects.count() == 0
    assert _names(draft, ModelElement) == []


def _names(version, model) -> list[str]:
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(model), current_id__isnull=False
    ).prefetch_related("current")
    return [row.current.name for row in rows]
