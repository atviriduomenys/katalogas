"""Build the Manifest of a version from its own rows, and store its structure errors (spec 6.5).

`build_manifest` runs every step at once. The post-processing job (`run_manifest_job`) runs the same steps in Celery,
with `Manifest.state` set at each one. A write only lands while the Manifest still carries the job's `task_id`, so a
cancelled job writes nothing.

The document is linked to the base first, then the dependency documents are included (spec 6.5, sample in the same order).
Spinta takes one language at a time (spec 6.9), so each step runs once per language, and the results are merged back into
the language maps of the document.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import deque
from functools import partial
from typing import Any, Iterable

from celery.result import AsyncResult
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import get_language

from django.contrib.contenttypes.models import ContentType

from vitrina.datasets.models import Dataset, DatasetRelation, Relation
from vitrina.structure import VersionStatus
from vitrina.structure import spinta as spinta_adapter
from vitrina.structure.file_import import allowed_is_names, owning_datasets
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import (
    MANIFEST_ACTIVE_STATES,
    BaseElement,
    Manifest,
    ManifestState,
    ServiceMember,
    Version,
    VersionElement,
)
from vitrina.structure.services import PINNED_RELATIONS, record_implied, write_structure_errors
from vitrina.structure.spinta import ManifestError

# Only these models of the base must match a model of the dataset (spec 5.8).
BASE_VISIBILITY = ["public", "package"]
# The errors of the base match. The other errors of the first copy are checked again on the whole document (see `_copy`).
BASE_ERROR_CODES = ("DefaultBaseNotFound",)

logger = logging.getLogger(__name__)


def build_manifest(version: Version) -> Manifest:
    """Store the `simple` document of `version` now, and replace its structure errors with the new ones."""
    copied: list[ManifestError] = []
    doc = _copy(version, copied)
    checked = _check(doc)
    with transaction.atomic():
        Manifest.objects.get_or_create(version=version)
        manifest = _save_document(version.pk, doc, task_id=None, state=ManifestState.DONE)
        _store_structure_errors(version, _merge_errors(copied, checked))
        record_implied(version, _implied_by_index(doc))
    return manifest


def ready_manifest(version: Version) -> Manifest | None:
    """The Manifest of `version` if it is current, else None. A draft's is missing or stale until its job is done (6.5),
    so the caller redirects to the status page. A released version has no job, so it is built now if needed."""
    manifest = Manifest.objects.filter(version=version).first()
    if not version.is_draft():
        return manifest if manifest is not None and not manifest.stale else build_manifest(version)
    if manifest is None or manifest.stale:
        return None
    return manifest


class ManifestNotExportable(Exception):
    """Spinta cannot write the Manifest as CSV, because one of its elements has no table form."""


def structure_csv(version: Version, language: str | None = None) -> bytes:
    """The CSV of the Manifest of `version`, in `language`. Builds the Manifest now if it is not current, for callers that
    cannot redirect."""
    manifest = ready_manifest(version) or build_manifest(version)
    return export_csv(manifest.document, language, version.dataset)


def export_csv(document: dict[str, Any], language: str | None = None, dataset: Dataset | None = None) -> bytes:
    """The CSV of a stored Manifest document, in `language` (spec 6.9). Raises `ManifestNotExportable` when Spinta cannot
    write it.

    `dataset` is the dataset of the document. An information system's CSV is named by its `is` row (D-107).
    """
    language = language or get_language() or settings.LANGUAGE_CODE
    flat = spinta_adapter.flatten(document, language)
    if dataset is not None and dataset.subclass.is_information_system:
        name = _is_file_name(document, allowed_is_names(dataset))
        flat = _named_as_is_file(_absolute_bases(flat, name), name)
    text = spinta_adapter.export(flat, "csv")
    if text is None:
        raise ManifestNotExportable(
            "Spinta cannot write this Manifest as CSV, because one of its elements has no table form."
        )
    return text


def _is_file_name(document: dict[str, Any], names: list[str]) -> str | None:
    """The `is` row that names an information system's CSV: the one that most of its own models are named under. With no
    model under any of them, the only `is` row. None keeps the catalogue name (D-107)."""
    header = next(iter(document.get("dataset", {})), None)
    if header is None or not names:
        return None
    counts = dict.fromkeys(sorted(names), 0)
    for path, row in document.get("model", {}).items():
        if (row.get("parent") or {}).get("path") == header:
            first = _under(path, header).partition("/")[0]
            if first in counts:
                counts[first] += 1
    best = max(counts, key=counts.__getitem__)
    if counts[best]:
        return best
    return names[0] if len(names) == 1 else None


def named_as_dependency(version: Version, document: dict[str, Any], flat: dict[str, Any]) -> dict[str, Any]:
    """The flattened dependency document named as the references of the importing version name it (D-111, the job's copy
    only): an information system by its `is` row (D-107), an APROF or dataset without its major. `flat` is changed in place."""
    if version.dataset.subclass.is_information_system:
        return _named_as_is_file(flat, _is_file_name(document, allowed_is_names(version.dataset)))
    header = next(iter(flat["dataset"]))
    if version.major is not None and header.endswith(f"/{version.major}"):
        _move_header(flat, header[: -len(f"/{version.major}")])
    return flat


def _absolute_bases(flat: dict[str, Any], name: str | None) -> dict[str, Any]:
    """Writes a base of another dataset as an absolute name, `/locn/AdminUnit` (D-107). `flat` is changed in place.
    A base is stored under the header by its name, so one whose name does not start with `name/` is another dataset's."""
    if name is None or not flat.get("base"):
        return flat
    header = next(iter(flat["dataset"]))
    renamed = {}
    for path in flat["base"]:
        relative = _under(path, header)
        if path.startswith(f"{header}/") and not relative.startswith(f"{name}/"):
            renamed[path] = f"{header}//{relative}"
    for type_ in flat:
        if type_ in spinta_adapter.SECTIONS:
            continue
        if type_ == "base":
            flat[type_] = {renamed.get(path, path): row for path, row in flat[type_].items()}
        for row in flat[type_].values():
            if row.get("base") in renamed:
                row["base"] = renamed[row["base"]]
    return flat


def _named_as_is_file(flat: dict[str, Any], name: str | None) -> dict[str, Any]:
    """The flattened document with the dataset named `name` (D-107). The header's path and the paths of its elements move
    to `name`, a model or a property keeps its name relative to `name`, and a property's reference loses the `name/` prefix.
    `flat` is changed in place; the stored document is not used here."""
    if name is None:
        return flat
    _move_header(flat, name)
    for row in flat.get("property", {}).values():
        given = row.get("given") or {}
        if given.get("type") == "ref" and given.get("ref", "").startswith(f"{name}/"):
            given["ref"] = given["ref"][len(name) + 1 :]
    return flat


def _move_header(flat: dict[str, Any], name: str) -> None:
    """Moves the header of the flattened document, and the paths under it, to `name`. References are not changed here."""
    header = next(iter(flat["dataset"]))
    for type_, rows in flat.items():
        if type_ in spinta_adapter.SECTIONS:
            continue
        moved = {}
        for path, row in rows.items():
            for key in ("resource", "base"):
                if isinstance(row.get(key), str):
                    row[key] = _as_is_path(row[key], header, name)
            if row.get("parent") and row["parent"].get("path"):
                row["parent"] = {**row["parent"], "path": _as_is_path(row["parent"]["path"], header, name)}
            moved[_as_is_path(path, header, name)] = row
        flat[type_] = moved


def _as_is_path(path: str, header: str, name: str) -> str:
    """A path under the header `header` moved to the dataset `name`: `name/x` stays `name/x`, `x` becomes `name/x`."""
    if path == header:
        return name
    if not path.startswith(f"{header}/"):
        return path
    relative = _under(path, header)
    return f"{name}/{_under(relative, name)}"


def _under(path: str, parent: str) -> str:
    return path[len(parent) + 1 :] if path.startswith(f"{parent}/") else path


def start_manifest_job(version: Version) -> str | None:
    """Queue a post-processing job for a draft and return its id. A running job is revoked (spec 6.5).

    The Manifest is stale until the job clears it. Nothing runs for a version that is not a draft.
    """
    if not version.is_draft():
        return None
    job_id = str(uuid.uuid4())
    with transaction.atomic():
        manifest, _ = Manifest.objects.get_or_create(version=version)
        manifest = Manifest.objects.select_for_update().get(pk=manifest.pk)
        previous = manifest.task_id if manifest.state in MANIFEST_ACTIVE_STATES else None
        manifest.stale = True
        manifest.state = ManifestState.QUEUED
        manifest.state_at = timezone.now()
        manifest.task_id = job_id
        manifest.error = None
        manifest.save(update_fields=["stale", "state", "state_at", "task_id", "error"])
    transaction.on_commit(partial(_enqueue, version.pk, job_id, previous))
    return job_id


class _StartJob:
    """An after-commit callback that starts the job of one version. Marked, so a transaction queues it once."""

    def __init__(self, version_id: int) -> None:
        self.version_id = version_id

    def __call__(self) -> None:
        if version := Version.objects.filter(pk=self.version_id).first():
            start_manifest_job(version)


def schedule_manifest_job(version_id: int) -> None:
    """Start the job of a draft after commit. Changes of one transaction start one job, not one per row."""
    for _sids, callback, _robust in transaction.get_connection().run_on_commit:
        if isinstance(callback, _StartJob) and callback.version_id == version_id:
            return
    transaction.on_commit(_StartJob(version_id))


def run_manifest_job(version_id: int, job_id: str) -> None:
    """The post-processing job: resolve, then check, then store the errors. Stops if `job_id` no longer owns the Manifest."""
    version = Version.objects.filter(pk=version_id).first()
    if version is None or not _claim(version_id, job_id, ManifestState.RESOLVING):
        return
    try:
        copied: list[ManifestError] = []
        doc = _copy(version, copied)
        if _save_document(version_id, doc, task_id=job_id, state=ManifestState.CHECKING) is None:
            return
        checked = _check(doc)
        _finish(version, job_id, _merge_errors(copied, checked), doc)
    except Exception as exc:
        logger.exception("Manifest job %s of version %s failed", job_id, version_id)
        Manifest.objects.filter(version_id=version_id, task_id=job_id).update(
            state=ManifestState.FAILED, state_at=timezone.now(), error=str(exc) or exc.__class__.__name__
        )


def _enqueue(version_id: int, job_id: str, previous: str | None) -> None:
    from vitrina.structure.tasks import build_manifest_task

    if previous:
        AsyncResult(previous).revoke()
    build_manifest_task.apply_async(args=[version_id], task_id=job_id)


def _claim(version_id: int, job_id: str, state: str) -> bool:
    return bool(
        Manifest.objects.filter(version_id=version_id, task_id=job_id).update(state=state, state_at=timezone.now())
    )


def _copy(version: Version, copied: list[ManifestError]) -> dict[str, Any]:
    """Link the own rows to the base, then include the dependency documents (spec 6.5). Two calls, in this order, for
    each language (spec 6.9). The result is the document with language maps.

    The first call reports as unresolved the references that the dependencies resolve, so only its base errors are kept.
    `check` reports the rest on the whole document.
    """
    own = render_manifest(version)
    arguments = base_arguments(version)
    dependencies = [(target, render_manifest(target)) for target in dependency_versions(version)]
    documents = {}
    for language in spinta_adapter.languages():
        linked = spinta_adapter.copy(
            spinta_adapter.flatten(own, language),
            "simple",
            on_error=partial(_keep_base_error, copied),
            **_in_language(arguments, language),
        )
        included = [
            named_as_dependency(target, document, spinta_adapter.flatten(document, language))
            for target, document in dependencies
        ]
        documents[language] = spinta_adapter.copy(linked, "simple", include=included)
    return spinta_adapter.unflatten(documents)


def _check(doc: dict[str, Any]) -> list[ManifestError]:
    """`check` of each language's flattened copy of `doc` (spec 6.5, 6.9). The errors of the languages are kept once."""
    return [
        error
        for language in spinta_adapter.languages()
        for error in spinta_adapter.check(spinta_adapter.flatten(doc, language))
    ]


def _in_language(arguments: dict[str, Any], language: str) -> dict[str, Any]:
    """The `base` argument of `copy` in `language`. The other arguments do not depend on the language."""
    if "base" not in arguments:
        return arguments
    return {**arguments, "base": [spinta_adapter.flatten(document, language) for document in arguments["base"]]}


def _keep_base_error(copied: list[ManifestError], error: ManifestError, _raised: bool) -> None:
    if error["code"] in BASE_ERROR_CODES:
        copied.append(error)


def base_targets(version: Version) -> list[Version]:
    """The versions that the base rows of `version` name, one for each other dataset (spec 6.4, 6.9). A base row names a
    model of another dataset (`/locn/AdminUnit`), and the dependency pin of the import gives that dataset's version.
    """
    base_rows = VersionElement.objects.filter(
        version=version,
        element_type=ContentType.objects.get_for_model(BaseElement),
        current_id__isnull=False,
    )
    names = BaseElement.objects.filter(pk__in=base_rows.values("current_id")).values_list("name", flat=True)
    owners = {owner.pk for name in names for owner in owning_datasets(name) if owner.pk != version.dataset_id}
    if not owners:
        return []
    rows = (
        DatasetRelation.objects.filter(
            version=version,
            relation__name=Relation.DEPENDENCY,
            part_of_id__in=owners,
            target_version__isnull=False,
        )
        .select_related("target_version")
        .order_by("pk")
    )
    return [row.target_version for row in rows]


def base_arguments(version: Version) -> dict[str, Any]:
    """The bases of `version` as `copy` arguments (spec 5.8, 6.9): its own base, the information system version pinned
    as the default base, and the versions its base rows name. Empty when there are none.
    """
    documents = [version.base] if version.base_id is not None else []
    documents += [target for target in base_targets(version) if target not in documents]
    if not documents:
        return {}
    return {"base": [render_manifest(document) for document in documents], "base_visibility": list(BASE_VISIBILITY)}


def dependency_documents(version: Version) -> list[dict[str, Any]]:
    """The own rows, with language maps, of every version that `version` reaches through pins (spec 6.4, 5.8), in
    discovery order."""
    return [render_manifest(target) for target in dependency_versions(version)]


def dependency_versions(version: Version) -> list[Version]:
    """Every version that `version` reaches through pins (spec 6.4, 5.8), in discovery order.

    Pins may form cycles, so each version is read once. `version` itself is marked seen first.
    """
    seen = {version.pk}
    found = []
    todo = deque(pinned_versions(version))
    while todo:
        target = todo.popleft()
        if target.pk in seen:
            continue
        seen.add(target.pk)
        found.append(target)
        todo.extend(pinned_versions(target))
    return found


def pinned_versions(version: Version) -> list[Version]:
    """The versions that `version` pins: its relation pins (spec 6.4), then its base (spec 5.8)."""
    pins = (
        DatasetRelation.objects.filter(
            version=version, relation__name__in=PINNED_RELATIONS, target_version__isnull=False
        )
        .select_related("target_version")
        .order_by("pk")
    )
    targets = [pin.target_version for pin in pins]
    return targets + ([version.base] if version.base_id is not None else [])


def mark_reaching_stale(version_ids: Iterable[int]) -> None:
    """Marks stale the draft Manifests of the versions that reach `version_ids`, and the composites of the draft service
    versions that hold one of them as a member (spec 6.5). Nothing is scheduled: the status view starts the job of a draft."""
    ids = set(version_ids)
    if not ids:
        return
    reached = reaching_version_ids(ids)
    Manifest.objects.filter(version_id__in=reached, version__status=VersionStatus.DRAFT).update(stale=True)
    services = ServiceMember.objects.filter(version_id__in=reached).values("service_version_id")
    Manifest.objects.filter(version_id__in=services, version__status=VersionStatus.DRAFT).update(stale=True)


def reaching_version_ids(version_ids: set[int]) -> set[int]:
    """`version_ids` and every version that reaches them through pins or base (spec 6.4, 5.8). One query per level of the
    walk. Each version is visited once, so a cycle ends."""
    reached = set(version_ids)
    frontier = set(version_ids)
    while frontier:
        pinning = DatasetRelation.objects.filter(
            relation__name__in=PINNED_RELATIONS, target_version_id__in=frontier, version__isnull=False
        ).values_list("version_id", flat=True)
        based = Version.objects.filter(base_id__in=frontier).values_list("pk", flat=True)
        frontier = set(pinning.union(based)) - reached
        reached |= frontier
    return reached


def _save_document(version_id: int, doc: dict[str, Any], task_id: str | None, state: str) -> Manifest | None:
    """Store the document and clear `stale`. With `task_id`, only the job that owns the Manifest may write (None if not)."""
    with transaction.atomic():
        owned = Manifest.objects.select_for_update().filter(version_id=version_id)
        if task_id is not None:
            owned = owned.filter(task_id=task_id)
        manifest = owned.first()
        if manifest is None:
            return None
        manifest.document = doc
        manifest.spinta_version = spinta_adapter.version()
        manifest.stale = False
        manifest.built_at = timezone.now()
        manifest.state = state
        manifest.state_at = timezone.now()
        manifest.error = None
        manifest.save()
    return manifest


def _finish(version: Version, job_id: str, errors: list[ManifestError], doc: dict[str, Any]) -> None:
    """Stores the errors and the implied values of the checked document, then marks the job done (spec 6.5)."""
    with transaction.atomic():
        manifest = Manifest.objects.select_for_update().filter(version=version, task_id=job_id).first()
        if manifest is None:
            return
        _store_structure_errors(version, errors)
        record_implied(version, _implied_by_index(doc))
        manifest.state = ManifestState.DONE
        manifest.state_at = timezone.now()
        manifest.error = None
        manifest.save()


def _implied_by_index(doc: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """The implied values of each own element of `doc`, by its index. Dependency elements have no index (spec 6.5)."""
    found = {}
    for type_, elements in doc.items():
        if type_ in ("spinta", "manifest"):
            continue
        for element in elements.values():
            if element.get("index") is not None:
                found[element["index"]] = element.get("implied") or {}
    return found


def _merge_errors(copied: list[ManifestError], checked: list[ManifestError]) -> list[ManifestError]:
    """`check` repeats the errors of `copy` on the same element, in strict form (an unresolved reference is a warning
    in `copy` and an error in `check`). So a copied error that `check` reports again is dropped. An error that every
    language reports is kept once."""
    reported = {_element_key(error) for error in checked}
    merged = [error for error in copied if _element_key(error) not in reported] + checked
    unique: dict[str, ManifestError] = {}
    for error in merged:
        unique.setdefault(json.dumps(error, sort_keys=True, default=str), error)
    return list(unique.values())


def _element_key(error: ManifestError) -> tuple:
    return error["code"], error["index"], error["key"]


def _store_structure_errors(version: Version, errors: list[ManifestError]) -> None:
    """Replaces the structure errors of the run with `errors`, and keeps the messages of the ignored `lang` rows of the
    last import (spec 6.5, 6.9)."""
    manifest = Manifest.objects.filter(version=version).first()
    ignored = list(manifest.import_errors) if manifest is not None else []
    write_structure_errors(version, [error["message"] for error in errors] + ignored)
