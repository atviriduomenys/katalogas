"""The errors of a structure import are shown on the structure page of the draft, for every dataset type (bug-10)."""

from __future__ import annotations

import html
from pathlib import Path
from unittest.mock import patch

import pytest
from django.urls import reverse
from django_webtest import DjangoTestApp
from webtest import Upload

from vitrina.datasets.factories import DCATResourceSubclassFactory, DatasetFactory
from vitrina.datasets.models import DCATResourceSubclass
from vitrina.orgs.factories import OrganizationFactory, WhitelistedCodeNameFactory
from vitrina.orgs.models import WhitelistedCodeName
from vitrina.structure.factories import get_or_create_root_draft
from vitrina.structure.imports import run_structure_import
from vitrina.structure.services import structure_error_messages
from vitrina.structure.manifest_build import run_manifest_job
from vitrina.structure.models import StructureImport, StructureImportState, Version
from vitrina.structure.tasks import build_manifest_task, run_structure_import_task
from vitrina.users.factories import UserFactory

GOLDEN = Path(__file__).parent / "golden"
VOCAB = GOLDEN / "vocab_locn.csv"
UNRESOLVED_REF = GOLDEN / "invalid_unresolved_ref.csv"
UNKNOWN_TYPE = GOLDEN / "invalid_unknown_type.csv"
CLEAN = GOLDEN / "clean_own_ref.csv"
# The four `ref` cells of vocab.csv name `skos/Concept`, a referenced block with no dataset (D-105).
VOCAB_ERRORS = [
    "Model 'skos/Concept' referenced by 'ref' property '{}' was not found in the manifest.".format(prop)
    for prop in ("code", "level", "locator_designator_type", "geometry_type")
]
UNKNOWN_TYPE_MESSAGE = "Unknown 'integr' type"
NOT_A_VOCAB_MESSAGE = 'The block "{}" is not a vocabulary prefix (vocab row) of the organization.'
QUEUED_LABEL = "Eilėje"
RUNNING_LABEL = "Vykdoma"

pytestmark = pytest.mark.django_db

# The name of the file's dataset, by subclass: an APROF's block must be a vocab row of its organization.
NAMES = {
    DCATResourceSubclass.APROF: "locn",
    DCATResourceSubclass.INFORMATION_SYSTEM: "datasets/gov/errors/information_system",
    DCATResourceSubclass.DATASET: "datasets/gov/errors/dataset",
}


def _draft(subclass: str, name: str, vocab: bool = True) -> Version:
    organization = OrganizationFactory()
    if subclass == DCATResourceSubclass.APROF and vocab:
        WhitelistedCodeNameFactory(organization=organization, code_name=name, allowed_where=[WhitelistedCodeName.VOCAB])
    if subclass == DCATResourceSubclass.INFORMATION_SYSTEM:
        WhitelistedCodeNameFactory(organization=organization, code_name=name, allowed_where=[WhitelistedCodeName.IS])
    dataset = DatasetFactory(
        metadata=name,
        organization=organization,
        subclass=DCATResourceSubclassFactory(name=subclass),
        title={"en": "Title", "lt": "Title"},
        description={"en": "Description", "lt": "Description"},
    )
    return get_or_create_root_draft(dataset)


def _file(path: Path, name: str) -> bytes:
    """The golden file with its dataset renamed to `name`."""
    golden_name = f"datasets/gov/golden/{path.stem}"
    return path.read_bytes().replace(golden_name.encode(), name.encode())


def _upload(app: DjangoTestApp, version: Version, file_name: str, data: bytes, on_commit):
    """Submits the import form of `version` and returns the record it queued."""
    dataset = version.dataset
    form = app.get(reverse("dataset-structure-import", args=[dataset.pk, version.pk])).forms["dataset-structure-form"]
    if dataset.subclass.is_aprof:
        form["upstream_version"] = "2.1.1"
    form["file"] = Upload(file_name, data)
    with on_commit(execute=True), patch.object(run_structure_import_task, "apply_async"):
        form.submit()
    return StructureImport.objects.order_by("pk").last()


def _run_jobs(record: StructureImport) -> None:
    """Runs the import job and the post-processing job of the draft, as the Celery worker does after the commit."""
    with patch.object(run_structure_import_task, "apply_async"), patch.object(build_manifest_task, "apply_async"):
        run_structure_import(record.pk, record.task_id)
    record.refresh_from_db()
    if record.state == StructureImportState.DONE:
        run_manifest_job(record.version.pk, record.version.manifest.task_id)


def _unresolved_message(name: str) -> str:
    return f"Model '{name}/Customer' referenced by 'ref' property 'customer' was not found in the manifest."


def _page(app: DjangoTestApp, version: Version) -> str:
    response = app.get(reverse("dataset-structure", args=[version.dataset.pk, version.pk]))
    return html.unescape(response.text)


@pytest.fixture
def superuser(app: DjangoTestApp):
    app.set_user(UserFactory(is_superuser=True))
    return app


@pytest.mark.parametrize("subclass", list(NAMES))
def test_a_file_spinta_rejects_shows_its_error_on_the_structure_page(
    superuser: DjangoTestApp, django_capture_on_commit_callbacks, subclass: str
):
    version = _draft(subclass, NAMES[subclass])
    record = _upload(
        superuser, version, "errors.csv", _file(UNRESOLVED_REF, NAMES[subclass]), django_capture_on_commit_callbacks
    )

    _run_jobs(record)

    assert _unresolved_message(NAMES[subclass]) in _page(superuser, version), "the error is not on the page"


@pytest.mark.parametrize("subclass", list(NAMES))
def test_a_row_spinta_cannot_read_shows_its_error_on_the_structure_page(
    superuser: DjangoTestApp, django_capture_on_commit_callbacks, subclass: str
):
    version = _draft(subclass, NAMES[subclass])
    record = _upload(
        superuser, version, "errors.csv", _file(UNKNOWN_TYPE, NAMES[subclass]), django_capture_on_commit_callbacks
    )

    _run_jobs(record)

    assert UNKNOWN_TYPE_MESSAGE in _page(superuser, version), "the error is not on the page"


def test_a_block_that_is_not_a_vocab_row_shows_its_message_once(
    superuser: DjangoTestApp, django_capture_on_commit_callbacks
):
    version = _draft(DCATResourceSubclass.APROF, "locn", vocab=False)
    record = _upload(superuser, version, "vocab.csv", VOCAB.read_bytes(), django_capture_on_commit_callbacks)

    _run_jobs(record)

    assert record.state == StructureImportState.FAILED
    page = _page(superuser, version)
    assert page.count(NOT_A_VOCAB_MESSAGE.format("locn")) == 1, "the message is not on the page once"


@pytest.mark.parametrize("subclass", list(NAMES))
def test_a_clean_file_shows_no_error(superuser: DjangoTestApp, django_capture_on_commit_callbacks, subclass: str):
    version = _draft(subclass, NAMES[subclass])
    record = _upload(superuser, version, "clean.csv", _file(CLEAN, NAMES[subclass]), django_capture_on_commit_callbacks)

    _run_jobs(record)

    assert record.state == StructureImportState.DONE
    assert structure_error_messages(version) == [], "a check error is stored for a clean file"
    assert 'id="structure-import"' not in _page(superuser, version), "an import box is on the page"


def test_the_vocab_file_shows_its_four_unresolved_references(
    superuser: DjangoTestApp, django_capture_on_commit_callbacks
):
    version = _draft(DCATResourceSubclass.APROF, "locn")
    record = _upload(superuser, version, "vocab.csv", VOCAB.read_bytes(), django_capture_on_commit_callbacks)

    _run_jobs(record)

    assert record.state == StructureImportState.DONE
    assert structure_error_messages(version) == VOCAB_ERRORS
    page = _page(superuser, version)
    for message in VOCAB_ERRORS:
        assert page.count(message) == 1, f"the message is not on the page once: {message}"


def test_a_running_import_shows_its_state(superuser: DjangoTestApp, django_capture_on_commit_callbacks):
    version = _draft(DCATResourceSubclass.DATASET, NAMES[DCATResourceSubclass.DATASET])
    record = _upload(
        superuser,
        version,
        "errors.csv",
        _file(UNRESOLVED_REF, NAMES[DCATResourceSubclass.DATASET]),
        django_capture_on_commit_callbacks,
    )
    StructureImport.objects.filter(pk=record.pk).update(state=StructureImportState.RUNNING)

    page = _page(superuser, version)

    assert "errors.csv" in page, "the file name is not on the page"
    assert RUNNING_LABEL in page, "the running state is not on the page"


def test_a_queued_import_shows_its_file_and_state(superuser: DjangoTestApp, django_capture_on_commit_callbacks):
    version = _draft(DCATResourceSubclass.DATASET, NAMES[DCATResourceSubclass.DATASET])
    _upload(
        superuser,
        version,
        "errors.csv",
        _file(UNRESOLVED_REF, NAMES[DCATResourceSubclass.DATASET]),
        django_capture_on_commit_callbacks,
    )

    page = _page(superuser, version)

    assert "errors.csv" in page, "the file name is not on the page"
    assert QUEUED_LABEL in page, "the queued state is not on the page"
