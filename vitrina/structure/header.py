"""The dataset header of a version: its index and its implied values, the owner's rules (spec 6.2, 6.9, task 26).

The given values are the manifest cells, written by the import. The implied values come from the catalogue and the
models, and are stored on `VersionElement.implied` by the post-processing job (`record_implied`).
"""

from __future__ import annotations

from django.contrib.contenttypes.models import ContentType

from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.resources.forms import CODE_ORDER
from vitrina.resources.models import DatasetDistribution
from vitrina.structure.element_reads import base_chain, element_child
from vitrina.structure.models import ModelElement, PrefixElement, Version, VersionElement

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

# Lowest first.
VISIBILITY_ORDER = ["private", "protected", "package", "public"]

# The visibility of a dataset with no model that has one (owner, 6.9).
LOWEST_VISIBILITY = "private"
# The visibility of an information system (6.9).
INFORMATION_SYSTEM_VISIBILITY = "package"


def header_index(version: Version, structure_id: int | None) -> int:
    """The index of the header: one more than the structure prefixes the manifest writes before it (6.9).

    The prefixes are the `PrefixElement` rows of the version with no owner (the structure's). `structure_id` is not read:
    it stays in the signature until the import callers stop passing it (35-1-05).
    """
    current = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(PrefixElement), current_id__isnull=False
    ).values("current_id")
    names = PrefixElement.objects.filter(pk__in=current, owner_uuid="").values_list("name", flat=True)
    return sum(1 for name in names if (name or "").strip()) + 1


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
    model_uuids = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(ModelElement), current_id__isnull=False
    ).values_list("uuid", flat=True)
    levels = [
        VISIBILITY_ORDER.index(name) for uuid in model_uuids if (name := model_visibility(version, uuid)) is not None
    ]
    return VISIBILITY_ORDER[max(levels)] if levels else LOWEST_VISIBILITY


def model_visibility(version: Version, model_uuid: str) -> str | None:
    """The given visibility of the model `model_uuid`, or the one of its base model when none is given (6.9).

    None when neither has one. A base model is read in its own version (the pinned information system), as `base_chain`
    reads it (5.8), not in the version being built.
    """
    own = element_child(version, ModelElement, model_uuid)
    if own is not None and own.visibility:
        return own.visibility
    for _base_version, _base_uuid, base in base_chain(version, model_uuid):
        if base.visibility:
            return base.visibility
    return None


def implied_eli(dataset: Dataset) -> str:
    """The URLs of the applicable legislation, sorted by URL, one per line (6.9)."""
    return "\n".join(sorted(dataset.applicable_legislation.values_list("url", flat=True)))
