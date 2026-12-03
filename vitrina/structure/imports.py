"""The structure import: an uploaded file is stored as it was sent, and a Celery job runs it (spec 6.6, 6.8 Phase 4).

The job claims its record with its task id, runs the file step, starts the post-processing of the draft (task 10), and
ends `done`. A failure is stored on the record. A job whose task id no longer matches the record writes nothing.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from functools import partial
from pathlib import PurePath

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from vitrina.structure.file_import import import_structure_file
from vitrina.structure.manifest_build import start_manifest_job
from vitrina.structure.models import StructureImport, StructureImportState, Version
from vitrina.structure.services import _ensure_draft

logger = logging.getLogger(__name__)

# The suffix of a file name and the Spinta format of its bytes (D-087, D-088, D-095). Any other suffix is refused.
FORMATS = {".csv": "csv", ".xlsx": "xlsx", ".txt": "ascii", ".ttl": "rdf"}


class UnsupportedFileFormat(ValueError):
    """The file name has no suffix of an accepted format."""


def format_of_file_name(file_name: str) -> str:
    """The Spinta format of a file, by the suffix of its name, in any case (D-088). Raises `UnsupportedFileFormat`."""
    suffix = PurePath(file_name).suffix.lower()
    if suffix not in FORMATS:
        accepted = ", ".join(FORMATS)
        raise UnsupportedFileFormat(f'The file "{file_name}" is not in an accepted format ({accepted}).')
    return FORMATS[suffix]


def upload_structure_import(
    version: Version, data: bytes, file_name: str, user=None, language: str | None = None
) -> StructureImport:
    """Store `data` as the import of the draft `version` and queue its job after commit. Refuses a released version
    and a file name with no accepted suffix, before any record is created. `language` defaults to the site's."""
    _ensure_draft(version)
    format_of_file_name(file_name)
    task_id = str(uuid.uuid4())
    record = StructureImport.objects.create(
        version=version,
        file_name=file_name,
        language=language or settings.LANGUAGE_CODE,
        content=data,
        sha256=hashlib.sha256(data).hexdigest(),
        task_id=task_id,
    )
    kwargs = {"_reversion_user_id": user.pk} if user is not None else {}
    transaction.on_commit(partial(_enqueue, record.pk, task_id, kwargs))
    return record


def shown_import(version: Version) -> StructureImport | None:
    """The latest import of `version` when it is queued, running or failed. A done import shows nothing (bug-10)."""
    record = StructureImport.objects.filter(version=version).order_by("-pk").first()
    return record if record is not None and record.state != StructureImportState.DONE else None


def run_structure_import(import_id: int, task_id: str) -> None:
    """The import job: read the file, then start the draft's post-processing. Writes only while `task_id` owns the record."""
    if not _claim(import_id, task_id):
        return
    try:
        structure_import = StructureImport.objects.select_related("version").get(pk=import_id)
        _read_file(structure_import)
        if not _owns(import_id, task_id):
            return
        start_manifest_job(structure_import.version)
    except Exception as exc:
        logger.exception("Structure import %s failed", import_id)
        _write(import_id, task_id, StructureImportState.FAILED, error=str(exc) or exc.__class__.__name__)
        return
    _write(import_id, task_id, StructureImportState.DONE)


def _read_file(structure_import: StructureImport) -> None:
    """The file step: Spinta reads the stored file into the draft, in one transaction (spec 6.6)."""
    import_structure_file(
        structure_import.version,
        bytes(structure_import.content),
        language=structure_import.language,
        format=format_of_file_name(structure_import.file_name),
    )


def _enqueue(import_id: int, task_id: str, kwargs: dict) -> None:
    from vitrina.structure.tasks import run_structure_import_task

    run_structure_import_task.apply_async(args=[import_id], kwargs=kwargs, task_id=task_id)


def _claim(import_id: int, task_id: str) -> bool:
    queued = StructureImport.objects.filter(pk=import_id, task_id=task_id, state=StructureImportState.QUEUED)
    return bool(queued.update(state=StructureImportState.RUNNING, state_at=timezone.now()))


def _owns(import_id: int, task_id: str) -> bool:
    return StructureImport.objects.filter(pk=import_id, task_id=task_id).exists()


def _write(import_id: int, task_id: str, state: str, error: str | None = None) -> None:
    StructureImport.objects.filter(pk=import_id, task_id=task_id).update(
        state=state, state_at=timezone.now(), error=error
    )
