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
from vitrina.structure.manifest_build import dependency_versions
from vitrina.structure.models import Manifest, ManifestState, ServiceMember, Version, VersionElement
from vitrina.structure.semver import VersionNumber
from vitrina.structure.services import PINNED_RELATIONS, is_major_unsupported, is_uapi_service, upstream_numbered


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
NO_MEMBERS_MESSAGE = _("Paslaugos versijoje nėra nei vieno duomenų rinkinio.")


def release_problems(version: Version, number: VersionNumber | None) -> list[ReleaseProblem]:
    """The checks that fail for releasing the draft `version` as `number`. Empty when every check passes.

    An APROF has no `number` (its upstream version is its number), and no change check (spec 5.7, D-094).
    A UAPI service has no element rows, so it has the member checks instead of the change checks (spec 5.7).
    """
    problems = []
    service = is_uapi_service(version.dataset)
    if upstream_numbered(version.dataset):
        if not version.upstream_version:
            problems.append(ReleaseProblem(None, _("Nenurodytas išorinis versijos numeris. Importuokite struktūrą.")))
    else:
        if _number_taken(version, number):
            problems.append(ReleaseProblem("number", _("Tokia versija jau išleista.")))
        if is_major_unsupported(version.dataset, number.major):
            problems.append(ReleaseProblem("number", _unsupported_major_message(number.major)))
        if service:
            problems += _member_problems(version)
        else:
            if (minimum := minimum_number(version)) is not None and number < minimum:
                problems.append(
                    ReleaseProblem(
                        "number", _("Pakeitimams reikia ne mažesnio numerio: %(minimum)s.") % {"minimum": minimum}
                    )
                )
            if not has_changes(version):
                problems.append(ReleaseProblem(None, _("Juodraštyje nėra pakeitimų.")))
    problems += _pin_problems(version)
    if not service:
        if _manifest_not_ready(version):
            problems.append(
                ReleaseProblem(None, _("Juodraščio Manifest dar atnaujinamas. Palaukite, kol baigsis apdorojimas."))
            )
        if has_structure_errors(version):
            problems.append(ReleaseProblem(None, STRUCTURE_ERRORS_MESSAGE))
    return problems


def _unsupported_major_message(major: int) -> str:
    text = _("Pagrindinės versijos %(major)s palaikymas nutrauktas. Išleiskite naują pagrindinę versiją.")
    return text % {"major": major}


def _member_problems(version: Version) -> list[ReleaseProblem]:
    """The checks of a service draft (spec 5.7): it has a member, no member is a draft, and every dataset its members reach
    through pins has a version number. A member that is also reached is checked as a member only."""
    members = list(ServiceMember.objects.filter(service_version=version).select_related("object", "version"))
    if not members:
        return [ReleaseProblem(None, NO_MEMBERS_MESSAGE)]
    problems = [
        ReleaseProblem(None, _("Duomenų rinkinio %(name)s versija yra juodraštis.") % {"name": member.object.title})
        for member in members
        if member.version.draft
    ]
    member_pks = {member.version_id for member in members}
    reached: dict[int, Version] = {}
    for member in members:
        for target in dependency_versions(member.version):
            if target.pk not in member_pks:
                reached.setdefault(target.pk, target)
    problems += [
        ReleaseProblem(
            None,
            _("Priklausomas duomenų rinkinys %(name)s neturi išleistos versijos su numeriu.")
            % {"name": target.dataset.title},
        )
        for target in reached.values()
        if not _has_number(target)
    ]
    return problems + _conflict_problems(members)


def _conflict_problems(members: list[ServiceMember]) -> list[ReleaseProblem]:
    """Rule 4: a dataset that the members reach, as members or through pins, at two different versions (spec 6.10, D-117).

    A member's own version counts too, so a member reached at another version is a conflict as well.
    """
    versions_of: dict[int, list[Version]] = {}
    for member in members:
        for version in [member.version, *dependency_versions(member.version)]:
            versions = versions_of.setdefault(version.dataset_id, [])
            if all(version.pk != seen.pk for seen in versions):
                versions.append(version)
    return [
        ReleaseProblem(
            None,
            _("Duomenų rinkinys %(name)s pasiekiamas skirtingomis versijomis: %(versions)s.")
            % {"name": versions[0].dataset.title, "versions": " ir ".join(version.label for version in versions)},
        )
        for versions in versions_of.values()
        if len(versions) > 1
    ]


def _has_number(version: Version) -> bool:
    """A released version has a number: its (major, minor, patch), or its upstream version for an APROF (spec 5.1)."""
    return not version.draft and (version.upstream_version is not None or version.major is not None)


def minimum_number(version: Version) -> VersionNumber | None:
    """The smallest number the changes allow, from the highest `kind` of the draft's rows (spec 6.7).

    None for a root draft (it has no parent to count from), for a draft with no change, and for an APROF.
    """
    if version.parent_id is None or upstream_numbered(version.dataset):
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
    """True when a row of the draft has a `kind` (spec 6.7). A draft with no element rows has no changes."""
    return VersionElement.objects.filter(version=version, kind__isnull=False).exists()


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
    """A stale Manifest, or one whose job is not done, blocks the release (spec 6.5)."""
    manifest = Manifest.objects.filter(version=version).first()
    return manifest is not None and (manifest.stale or manifest.state != ManifestState.DONE)
