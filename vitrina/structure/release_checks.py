"""The checks a draft must pass before it is released (spec 5.4, 6.4, 6.5, 6.7).

`release_problems` returns every failing check, so the form shows all of them. `release_draft` runs the same checks and
raises `ReleaseBlocked`.
"""

from __future__ import annotations

from typing import NamedTuple

from django.contrib.contenttypes.models import ContentType
from django.utils.translation import gettext_lazy as _

from vitrina.comments.models import Comment
from vitrina.datasets.models import DatasetRelation
from vitrina.structure import ChangeKind
from vitrina.structure.models import MANIFEST_ACTIVE_STATES, Manifest, Metadata, Version, VersionElement
from vitrina.structure.semver import VersionNumber
from vitrina.structure.services import PINNED_RELATIONS


class ReleaseProblem(NamedTuple):
    """A failing check: the form field it belongs to (None for the whole form), and its message."""

    field: str | None
    message: str


class ReleaseBlocked(Exception):
    """Raised by `release_draft` when a check fails. Nothing is released."""

    def __init__(self, problems: list[ReleaseProblem]) -> None:
        super().__init__("; ".join(str(problem.message) for problem in problems))
        self.problems = problems


STRUCTURE_ERRORS_MESSAGE = _("Juodraštyje yra struktūros klaidų. Ištaisykite jas prieš išleidžiant.")


def release_problems(version: Version, number: VersionNumber) -> list[ReleaseProblem]:
    """The checks that fail for releasing the draft `version` as `number`. Empty when every check passes."""
    problems = []
    if _number_taken(version, number):
        problems.append(ReleaseProblem("number", _("Tokia versija jau išleista.")))
    if (minimum := minimum_number(version)) is not None and number < minimum:
        problems.append(
            ReleaseProblem("number", _("Pakeitimams reikia ne mažesnio numerio: %(minimum)s.") % {"minimum": minimum})
        )
    if not has_changes(version):
        problems.append(ReleaseProblem(None, _("Juodraštyje nėra pakeitimų.")))
    problems += _pin_problems(version)
    if _manifest_not_ready(version):
        problems.append(
            ReleaseProblem(None, _("Juodraščio Manifest dar atnaujinamas. Palaukite, kol baigsis apdorojimas."))
        )
    if has_structure_errors(version):
        problems.append(ReleaseProblem(None, STRUCTURE_ERRORS_MESSAGE))
    return problems


def minimum_number(version: Version) -> VersionNumber | None:
    """The smallest number the changes allow, from the highest `kind` of the draft's rows (spec 6.7).

    None for a root draft (it has no parent to count from) and for a draft with no change.
    """
    if version.parent_id is None:
        return None
    kinds = set(VersionElement.objects.filter(version=version, kind__isnull=False).values_list("kind", flat=True))
    parent = version.parent.number
    if ChangeKind.MAJOR in kinds:
        return VersionNumber(parent.major + 1, 0, 0)
    if ChangeKind.MINOR in kinds:
        return VersionNumber(parent.major, parent.minor + 1, 0)
    if ChangeKind.PATCH in kinds:
        return VersionNumber(parent.major, parent.minor, parent.patch + 1)
    return None


def has_changes(version: Version) -> bool:
    """True when a row of the draft has a `kind` (spec 6.7). A draft with no element rows yet counts its Metadata rows."""
    rows = VersionElement.objects.filter(version=version)
    if rows.exists():
        return rows.filter(kind__isnull=False).exists()
    return Metadata.objects.filter(metadata_version=version).exists()


def has_structure_errors(version: Version) -> bool:
    """True when the last run of the check stored a structure error on `version` (spec 6.5)."""
    ct = ContentType.objects.get_for_model(Version)
    return Comment.objects.filter(content_type=ct, object_id=version.pk, type=Comment.STRUCTURE_ERROR).exists()


def _number_taken(version: Version, number: VersionNumber) -> bool:
    return version.dataset.dataset_version.filter(
        draft=False, major=number.major, minor=number.minor, patch=number.patch
    ).exists()


def _pin_problems(version: Version) -> list[ReleaseProblem]:
    """Every relation pin and the base pin must be a released version (spec 6.4, 5.8). An unresolved pin fails too."""
    problems = []
    relations = DatasetRelation.objects.filter(version=version, relation__name__in=PINNED_RELATIONS).select_related(
        "part_of", "target_version"
    )
    for relation in relations:
        if relation.target_version is None or relation.target_version.draft:
            problems.append(
                ReleaseProblem(
                    None,
                    _("Ryšys su %(name)s turi būti susietas su išleista versija.") % {"name": relation.part_of.name},
                )
            )
    if version.base_id is not None and version.base.draft:
        problems.append(ReleaseProblem(None, _("Bazinė versija turi būti išleista versija.")))
    return problems


def _manifest_not_ready(version: Version) -> bool:
    """A stale Manifest, or one whose job is still running, blocks the release (spec 6.5)."""
    manifest = Manifest.objects.filter(version=version).first()
    return manifest is not None and (manifest.stale or manifest.state in MANIFEST_ACTIVE_STATES)
