"""The dataset header of a version: its index and its implied values, the owner's rules (spec 6.2, 6.9, task 26).

The given values are the manifest cells, written by the import. The implied values come from the catalogue and the
models, and are stored on `VersionElement.implied` by the post-processing job (`record_implied`).
"""

from __future__ import annotations

from django.contrib.contenttypes.models import ContentType
from django.db.models import F

from vitrina.datasets.models import Dataset, DatasetStructure, DCATResourceSubclass
from vitrina.resources.forms import CODE_ORDER
from vitrina.resources.models import DatasetDistribution
from vitrina.structure.models import Metadata, Model, Prefix, Version

# Catalogue access rights to the manifest `access` (6.9). No value (null) gives "".
ACCESS_IMPLIED = {
    Dataset.PUBLIC: "open",
    Dataset.RESTRICTED: "public",
    Dataset.NON_PUBLIC: "protected",
    Dataset.CONFIDENTIAL: "private",
}

# The distribution status codes (`CODE_ORDER`) to the manifest `status`. PLANNED has no value (6.9).
STATUS_IMPLIED = {
    "COMPLETED": "completed",
    "DEVELOP": "develop",
    "DEPRECATED": "deprecated",
    "WITHDRAWN": "withdrawn",
}

# Lowest first. The position is the number of the visibility (`Metadata.visibility`).
VISIBILITY_ORDER = ["private", "protected", "package", "public"]

_VISIBILITY_NAMES = {
    Metadata.PRIVATE: "private",
    Metadata.PROTECTED: "protected",
    Metadata.PACKAGE: "package",
    Metadata.VISIBILITY_PUBLIC: "public",
}

# The visibility of a dataset with no model that has one (owner, 6.9).
LOWEST_VISIBILITY = "private"
# The visibility of an information system (6.9).
INFORMATION_SYSTEM_VISIBILITY = "package"


def header_index(version: Version, structure_id: int | None) -> int:
    """The index of the header: one more than the structure prefixes the manifest writes before it (6.9).

    `structure_id` is the current structure of the dataset, as the manifest reads it. It is passed, not read, because the
    import may run before the view saves the dataset.
    """
    if structure_id is None:
        return 1
    prefixes = Prefix.objects.filter(
        content_type=ContentType.objects.get_for_model(DatasetStructure),
        object_id=structure_id,
        metadata_version=version,
    )
    written = 0
    for prefix in prefixes:
        meta = _first(prefix.metadata, version)
        if meta is not None and (meta.name or "").strip():
            written += 1
    return written + 1


def implied_header(version: Version) -> dict[str, str]:
    """The implied values of the header of `version`, by manifest field (6.9)."""
    dataset = version.dataset
    return {
        "access": implied_access(dataset),
        "status": implied_status(dataset),
        "visibility": implied_visibility(dataset, version),
        "eli": implied_eli(dataset),
    }


def implied_access(dataset: Dataset) -> str:
    return ACCESS_IMPLIED.get(dataset.access_rights, "")


def implied_status(dataset: Dataset) -> str:
    """The most complete status of the dataset's distributions (`CODE_ORDER`). PLANNED, or none, gives ""."""
    codes = set(
        DatasetDistribution.objects.filter(dataset=dataset, status__isnull=False).values_list("status__code", flat=True)
    )
    for code in CODE_ORDER:
        if code in codes:
            return STATUS_IMPLIED.get(code, "")
    return ""


def implied_visibility(dataset: Dataset, version: Version) -> str:
    """`package` for an information system, the highest visibility of the models for a dataset, else "" (6.9)."""
    subclass = dataset.subclass.name
    if subclass == DCATResourceSubclass.INFORMATION_SYSTEM:
        return INFORMATION_SYSTEM_VISIBILITY
    if subclass != DCATResourceSubclass.DATASET:
        return ""
    levels = [
        VISIBILITY_ORDER.index(name)
        for model in Model.objects.filter(dataset=dataset, metadata_version=version)
        if (name := model_visibility(model)) is not None
    ]
    return VISIBILITY_ORDER[max(levels)] if levels else LOWEST_VISIBILITY


def model_visibility(model: Model) -> str | None:
    """The given visibility of `model`, or the one of its base model when none is given (6.9). None when neither has one.

    A base model is read in its own version (the pinned information system), not in the version being built.
    """
    seen: set[int] = set()
    while model is not None and model.pk not in seen:
        seen.add(model.pk)
        meta = _first(model.metadata, model.metadata_version)
        if meta is not None and meta.visibility is not None:
            return _VISIBILITY_NAMES.get(meta.visibility)
        model = model.base.model if model.base_id is not None else None
    return None


def implied_eli(dataset: Dataset) -> str:
    """The URLs of the applicable legislation, sorted by URL, one per line (6.9)."""
    return "\n".join(sorted(dataset.applicable_legislation.values_list("url", flat=True)))


def _first(rows, version: Version) -> Metadata | None:
    """The first Metadata row of `version`, by `order` (nulls last), as the manifest reads it."""
    return rows.filter(metadata_version=version).order_by(F("order").asc(nulls_last=True), "pk").first()
