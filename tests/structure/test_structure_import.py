"""The structure import: the upload record and its Celery job skeleton (spec 6.6 steps 1 and 4, 6.8 Phase 4)."""

from __future__ import annotations

import hashlib
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.imports import (
    UnsupportedFileFormat,
    format_of_file_name,
    run_structure_import,
    upload_structure_import,
)
from vitrina.structure.models import Manifest, ManifestState, StructureImport, StructureImportState
from vitrina.structure.services import FrozenVersionError
from vitrina.structure.tasks import build_manifest_task, run_structure_import_task
from vitrina.users.factories import UserFactory

# Not UTF-8, with a BOM and CRLF, so any text round trip would change it.
UPLOAD = b"\xef\xbb\xbfname,type\r\nPerson,model\r\n\xff\x00"
# A structure the job can read: the dataset row of the draft's dataset (the factory's default name), with no elements.
VALID = (
    b"id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,"
    b"description\n,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,Title,Description\n"
)


@pytest.fixture
def broker():
    """The Celery enqueue of both jobs, without a broker."""
    with (
        patch.object(run_structure_import_task, "apply_async") as run_apply,
        patch.object(build_manifest_task, "apply_async") as build_apply,
    ):
        yield SimpleNamespace(run=run_apply, build=build_apply)


@pytest.fixture
def draft():
    return VersionFactory(status=VersionStatus.DRAFT)


# Names with no accepted suffix: the Spinta manifest JSON, the tabular JSON, ODS, and names with no suffix.
REFUSED_NAMES = [
    "structure.simple.json",
    "structure.json",
    "structure.ods",
    "structure.pdf",
    "structure",
    "structure.csv.zip",
]


def _upload(version, data: bytes = UPLOAD, **kwargs) -> StructureImport:
    return upload_structure_import(version, data, "structure.csv", **kwargs)


def _stored(record: StructureImport) -> StructureImport:
    return StructureImport.objects.get(pk=record.pk)


# Upload


@pytest.mark.django_db
def test_upload__queues_the_import_with_a_job_id(draft, broker):
    record = _upload(draft)

    assert record.version == draft
    assert record.state == StructureImportState.QUEUED
    assert record.file_name == "structure.csv"
    assert record.error is None
    assert record.state_at is not None
    assert uuid.UUID(record.task_id)


@pytest.mark.django_db
def test_upload__stores_the_bytes_unchanged_and_their_sha256(draft, broker):
    record = _upload(draft)

    stored = _stored(record)
    assert bytes(stored.content) == UPLOAD
    assert stored.sha256 == hashlib.sha256(UPLOAD).hexdigest()
    assert len(stored.sha256) == 64


@pytest.mark.django_db
def test_upload__enqueues_the_job_on_commit_with_its_task_id(draft, broker, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        record = _upload(draft)
        broker.run.assert_not_called()

    broker.run.assert_called_once_with(args=[record.pk], kwargs={}, task_id=record.task_id)


@pytest.mark.django_db
def test_upload__passes_the_user_to_the_job_for_reversion(draft, broker, django_capture_on_commit_callbacks):
    user = UserFactory()

    with django_capture_on_commit_callbacks(execute=True):
        record = _upload(draft, user=user)

    broker.run.assert_called_once_with(args=[record.pk], kwargs={"_reversion_user_id": user.pk}, task_id=record.task_id)


@pytest.mark.django_db
@pytest.mark.parametrize("status", [VersionStatus.PRE_RELEASE, VersionStatus.STABLE])
def test_upload__released_version_is_refused_and_creates_no_record(status, broker, django_capture_on_commit_callbacks):
    version = VersionFactory(status=status)

    with django_capture_on_commit_callbacks(execute=True), pytest.raises(FrozenVersionError):
        _upload(version)

    assert not StructureImport.objects.exists()
    broker.run.assert_not_called()


# The job: states


@pytest.mark.django_db
def test_job__queued_then_running_then_done(draft, broker):
    record = _upload(draft)
    seen = []

    def read_file(structure_import):
        seen.append((structure_import.state, structure_import.state_at))

    with patch("vitrina.structure.imports._read_file", side_effect=read_file):
        run_structure_import(record.pk, record.task_id)

    stored = _stored(record)
    assert [state for state, _ in seen] == [StructureImportState.RUNNING]
    assert seen[0][1] > record.state_at
    assert stored.state == StructureImportState.DONE
    assert stored.state_at > seen[0][1]
    assert stored.error is None


@pytest.mark.django_db
@pytest.mark.parametrize("step", ["read", "start"])
def test_job__a_failing_step_stores_the_error_and_does_not_raise(step, draft, broker):
    record = _upload(draft, VALID)
    target = (
        "vitrina.structure.imports._read_file" if step == "read" else "vitrina.structure.imports.start_manifest_job"
    )

    with patch(target, side_effect=RuntimeError("Spinta is down")):
        run_structure_import(record.pk, record.task_id)

    stored = _stored(record)
    assert stored.state == StructureImportState.FAILED
    assert stored.error == "Spinta is down"
    assert stored.state_at >= record.state_at
    assert not Manifest.objects.filter(version=draft).exists()


@pytest.mark.django_db
def test_job__runs_once_per_upload(draft, broker):
    record = _upload(draft)

    with patch("vitrina.structure.imports._read_file") as read_file:
        run_structure_import(record.pk, record.task_id)
        run_structure_import(record.pk, record.task_id)

    read_file.assert_called_once()
    assert _stored(record).state == StructureImportState.DONE


# The job: stale job ids


@pytest.mark.django_db
def test_job__stale_task_id_writes_nothing(draft, broker):
    record = _upload(draft)
    before = _stored(record)

    with (
        patch("vitrina.structure.imports._read_file") as read_file,
        patch("vitrina.structure.imports.start_manifest_job") as start,
    ):
        run_structure_import(record.pk, "other-job")

    read_file.assert_not_called()
    start.assert_not_called()
    stored = _stored(record)
    assert (stored.state, stored.state_at, stored.error, stored.task_id) == (
        before.state,
        before.state_at,
        before.error,
        before.task_id,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("fails", [False, True])
def test_job__superseded_while_running_writes_no_result(fails, draft, broker):
    record = _upload(draft)

    def supersede(structure_import):
        StructureImport.objects.filter(pk=structure_import.pk).update(task_id="newer-job")
        if fails:
            raise RuntimeError("boom")

    with (
        patch("vitrina.structure.imports._read_file", side_effect=supersede),
        patch("vitrina.structure.imports.start_manifest_job") as start,
    ):
        run_structure_import(record.pk, record.task_id)

    start.assert_not_called()
    stored = _stored(record)
    assert stored.task_id == "newer-job"
    assert stored.state == StructureImportState.RUNNING
    assert stored.error is None


# The job: post-processing


@pytest.mark.django_db
def test_job__ends_by_starting_the_post_processing_of_the_draft(draft, broker, django_capture_on_commit_callbacks):
    record = _upload(draft, VALID)

    with django_capture_on_commit_callbacks(execute=True):
        run_structure_import(record.pk, record.task_id)

    manifest = Manifest.objects.get(version=draft)
    assert manifest.stale is True
    assert manifest.state == ManifestState.QUEUED
    assert manifest.task_id
    # The file's writes start the job on commit too, and the job's own start revokes that one: the job the Manifest holds
    # is the last one queued.
    assert broker.build.call_args.kwargs["task_id"] == manifest.task_id
    assert broker.build.call_args.kwargs["args"] == [draft.pk]
    assert _stored(record).state == StructureImportState.DONE


# The Celery task


@pytest.mark.django_db
def test_task__runs_the_job_under_its_task_id(draft, broker):
    record = _upload(draft, VALID)

    run_structure_import_task.apply(args=[record.pk], task_id=record.task_id)

    assert _stored(record).state == StructureImportState.DONE


# Formats (sl-01, D-088): the format is the suffix of the file name, and any other name is refused


@pytest.mark.parametrize(
    ("file_name", "format_"),
    [
        ("structure.csv", "csv"),
        ("structure.xlsx", "xlsx"),
        ("structure.txt", "ascii"),
        ("STRUCTURE.XLSX", "xlsx"),
        ("structure.ttl", "rdf"),
        ("STRUCTURE.TTL", "rdf"),
    ],
)
def test_format_of_file_name__maps_the_accepted_suffixes(file_name, format_):
    assert format_of_file_name(file_name) == format_


@pytest.mark.parametrize("file_name", REFUSED_NAMES)
def test_format_of_file_name__refuses_any_other_name(file_name):
    with pytest.raises(UnsupportedFileFormat):
        format_of_file_name(file_name)


@pytest.mark.django_db
@pytest.mark.parametrize("file_name", REFUSED_NAMES)
def test_upload__a_refused_name_creates_no_record_and_queues_nothing(
    file_name, draft, broker, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True), pytest.raises(UnsupportedFileFormat):
        upload_structure_import(draft, UPLOAD, file_name)

    assert not StructureImport.objects.exists()
    broker.run.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("file_name", ["structure.xlsx", "structure.txt"])
def test_upload__an_accepted_name_is_stored_and_queued(file_name, draft, broker, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        record = upload_structure_import(draft, UPLOAD, file_name)

    stored = _stored(record)
    assert stored.file_name == file_name
    assert bytes(stored.content) == UPLOAD
    broker.run.assert_called_once_with(args=[record.pk], kwargs={}, task_id=record.task_id)
