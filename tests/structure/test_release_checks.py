"""Release checks: each check blocks the release, and the form shows its reason (spec 5.4, 5.8, 6.4, 6.5, 6.7)."""

from __future__ import annotations

import datetime
from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone
from django_webtest import DjangoTestApp

from tests.structure.helpers import add_header_element, legacy_metadata_row
from tests.structure.test_base_pin import _child, _information_system
from tests.structure.test_manifest import _version
from vitrina.comments.models import Comment
from vitrina.datasets.factories import DatasetFactory, RelationFactory
from vitrina.datasets.models import Relation
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Manifest, ManifestState, Metadata, Prefix, Version, VersionElement
from vitrina.structure.release_checks import ReleaseBlocked, has_changes, release_problems
from vitrina.structure.semver import VersionNumber, parse_version_number
from vitrina.structure.services import add_relation, create_draft, open_root_draft, pin_base, release_draft
from vitrina.users.factories import UserFactory

BASIC = ("models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description")
RELEASE_DATE = timezone.make_aware(datetime.datetime.combine(datetime.date(2099, 1, 15), datetime.time.min))
NO_CHANGES = "Juodraštyje nėra pakeitimų."
UNRELEASED_PIN = "Ryšys su %s turi būti susietas su išleista versija."
UNRELEASED_BASE = "Bazinė versija turi būti išleista versija."
MANIFEST_BUSY = "Juodraščio Manifest dar atnaujinamas. Palaukite, kol baigsis apdorojimas."
STRUCTURE_ERRORS = "Juodraštyje yra struktūros klaidų. Ištaisykite jas prieš išleidžiant."


def _released(dataset, major: int, minor: int = 0, patch: int = 0) -> Version:
    return VersionFactory(
        dataset=dataset,
        draft=False,
        status=VersionStatus.PRE_RELEASE,
        major=major,
        minor=minor,
        patch=patch,
        released=timezone.now(),
    )


def _draft_with_rows(dataset, parent: Version | None = None) -> Version:
    """A draft that holds one own row of kind PATCH, so that only the checks under test can fail."""
    draft = create_draft(dataset, parent=parent)
    add_header_element(draft, dataset.name)
    _row_of_kind(draft, ChangeKind.PATCH, uuid="draft")
    return draft


def _messages(problems) -> list[str]:
    return [str(problem.message) for problem in problems]


def _empty_root_draft(dataset) -> Version:
    """The root draft without its dataset header row. DatasetFactory adds that row, the create views do too."""
    draft = create_draft(dataset)
    Metadata.objects.filter(metadata_version=draft).delete()
    return draft


def _structure_error(draft: Version) -> None:
    Comment.objects.create(
        user=UserFactory(),
        content_type=ContentType.objects.get_for_model(Version),
        object_id=draft.pk,
        type=Comment.STRUCTURE_ERROR,
        body="Klaida",
    )


# Check 1: the number is unique among the released versions.


@pytest.mark.django_db
def test_taken_number_is_a_problem_on_the_number_field():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    _released(dataset, 1, 1, 0)
    draft = _draft_with_rows(dataset, released)

    problems = release_problems(draft, VersionNumber(1, 1, 0))

    assert [(problem.field, str(problem.message)) for problem in problems] == [
        ("number", "Tokia versija jau išleista.")
    ]


@pytest.mark.django_db
def test_free_number_is_not_a_problem():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = _draft_with_rows(dataset, released)

    assert release_problems(draft, VersionNumber(1, 1, 0)) == []


# Check 2: the minimum number from `kind` (spec 6.7).


def _row_of_kind(draft: Version, kind: str | None, uuid: str = "a1b2c3") -> None:
    """A row of `draft` that changed `kind`. Its element is a Prefix, the stand-in of the element tests."""
    old = Prefix.objects.create(name="old", uri="http://example.com/old/")
    new = Prefix.objects.create(name="new", uri="http://example.com/new/")
    VersionElement.objects.create(
        version=draft,
        element_type=ContentType.objects.get_for_model(Prefix),
        uuid=uuid,
        current_id=new.pk,
        previous_id=old.pk,
        kind=kind,
        origin=draft,
        index=0,
    )


def _set_major_row(draft: Version) -> None:
    _row_of_kind(draft, ChangeKind.MAJOR)


@pytest.mark.django_db
def test_minor_number_is_blocked_for_a_draft_with_a_major_row():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = _draft_with_rows(dataset, released)
    _set_major_row(draft)

    problems = release_problems(draft, VersionNumber(1, 1, 0))

    assert [problem.field for problem in problems] == ["number"]


# A PATCH draft has no number below its minimum that is not taken, so only MAJOR and MINOR are listed here.
@pytest.mark.parametrize(
    ("kind", "number", "minimum"), [(ChangeKind.MAJOR, "1.9.9", "2.0.0"), (ChangeKind.MINOR, "1.0.9", "1.1.0")]
)
@pytest.mark.django_db
def test_number_below_the_minimum_of_the_highest_kind_is_blocked(kind, number, minimum):
    dataset = DatasetFactory()
    draft = _draft_with_rows(dataset, _released(dataset, 1, 0, 0))
    _row_of_kind(draft, kind)
    _row_of_kind(draft, ChangeKind.PATCH, uuid="other")

    problems = release_problems(draft, parse_version_number(number))

    assert [(problem.field, str(problem.message)) for problem in problems] == [
        ("number", f"Pakeitimams reikia ne mažesnio numerio: {minimum}.")
    ]


@pytest.mark.parametrize(
    ("kind", "number"),
    [(ChangeKind.MAJOR, "2.0.0"), (ChangeKind.MINOR, "1.1.0"), (ChangeKind.PATCH, "1.0.1")],
)
@pytest.mark.django_db
def test_number_at_the_minimum_of_the_highest_kind_is_allowed(kind, number):
    dataset = DatasetFactory()
    draft = _draft_with_rows(dataset, _released(dataset, 1, 0, 0))
    _row_of_kind(draft, kind)

    assert release_problems(draft, parse_version_number(number)) == []


@pytest.mark.django_db
def test_root_draft_has_no_minimum_number():
    dataset = DatasetFactory()
    draft = _empty_root_draft(dataset)
    _row_of_kind(draft, ChangeKind.MAJOR)

    assert release_problems(draft, VersionNumber(1, 0, 0)) == []


# Check 3: every relation pin and the base pin is a released version.


@pytest.fixture
def dependency() -> Relation:
    return RelationFactory(name=Relation.DEPENDENCY)


@pytest.mark.django_db
def test_relation_pinned_to_a_draft_blocks_the_release(dependency):
    dataset, part_of = DatasetFactory(), DatasetFactory()
    draft = _draft_with_rows(dataset, _released(dataset, 1))
    add_relation(draft, dependency, part_of, target_version=create_draft(part_of))

    assert _messages(release_problems(draft, VersionNumber(2, 0, 0))) == [UNRELEASED_PIN % part_of.name]


@pytest.mark.django_db
def test_relation_pinned_to_a_draft_passes_once_the_draft_is_released(dependency):
    dataset, part_of = DatasetFactory(), DatasetFactory()
    draft = _draft_with_rows(dataset, _released(dataset, 1))
    target_draft = create_draft(part_of)
    add_relation(draft, dependency, part_of, target_version=target_draft)
    Version.objects.filter(pk=target_draft.pk).update(draft=False, major=1, minor=0, patch=0)

    assert _messages(release_problems(draft, VersionNumber(2, 0, 0))) == []


@pytest.mark.django_db
def test_unresolved_relation_blocks_the_release(dependency):
    dataset, part_of = DatasetFactory(), DatasetFactory()
    draft = _draft_with_rows(dataset, _released(dataset, 1))
    add_relation(draft, dependency, part_of)

    assert _messages(release_problems(draft, VersionNumber(2, 0, 0))) == [UNRELEASED_PIN % part_of.name]


@pytest.mark.django_db
def test_relation_pinned_to_a_released_version_passes(dependency):
    dataset, part_of = DatasetFactory(), DatasetFactory()
    _released(part_of, 1)
    draft = _draft_with_rows(dataset, _released(dataset, 1))
    add_relation(draft, dependency, part_of)

    assert release_problems(draft, VersionNumber(2, 0, 0)) == []


@pytest.mark.django_db
def test_base_pinned_to_a_draft_blocks_the_release():
    information_system = _information_system()
    child = _child(information_system)
    draft = _draft_with_rows(child)
    pin_base(draft, open_root_draft(information_system))

    assert _messages(release_problems(draft, VersionNumber(1, 0, 0))) == [UNRELEASED_BASE]


@pytest.mark.django_db
def test_base_pinned_to_a_released_version_passes():
    information_system = _information_system()
    base = _released(information_system, 1)
    child = _child(information_system)
    draft = _draft_with_rows(child)
    pin_base(draft, base)

    assert release_problems(draft, VersionNumber(1, 0, 0)) == []


@pytest.mark.django_db
def test_no_base_is_not_a_problem():
    dataset = DatasetFactory()

    assert release_problems(_draft_with_rows(dataset), VersionNumber(1, 0, 0)) == []


# Check 4: the Manifest is not stale and its job is not running.


@pytest.mark.django_db
def test_stale_manifest_blocks_the_release():
    dataset = DatasetFactory()
    draft = _draft_with_rows(dataset)
    Manifest.objects.create(version=draft, stale=True, state=ManifestState.DONE)

    assert _messages(release_problems(draft, VersionNumber(1, 0, 0))) == [MANIFEST_BUSY]


@pytest.mark.django_db
def test_running_manifest_job_blocks_the_release():
    dataset = DatasetFactory()
    draft = _draft_with_rows(dataset)
    Manifest.objects.create(version=draft, stale=False, state=ManifestState.CHECKING)

    assert _messages(release_problems(draft, VersionNumber(1, 0, 0))) == [MANIFEST_BUSY]


@pytest.mark.django_db
def test_fresh_manifest_passes():
    dataset = DatasetFactory()
    draft = _draft_with_rows(dataset)
    Manifest.objects.create(version=draft, stale=False, state=ManifestState.DONE)

    assert release_problems(draft, VersionNumber(1, 0, 0)) == []


# Check 5: no structure error from the last run.


@pytest.mark.django_db
def test_structure_error_from_the_last_run_blocks_the_release():
    dataset = DatasetFactory()
    draft = _draft_with_rows(dataset)
    _structure_error(draft)

    assert _messages(release_problems(draft, VersionNumber(1, 0, 0))) == [STRUCTURE_ERRORS]


# Check 6: a draft with no changes cannot be released. Rows with kind `null` do not count (spec 6.7).


@pytest.mark.django_db
def test_root_draft_without_rows_blocks_the_release():
    dataset = DatasetFactory()

    assert _messages(release_problems(_empty_root_draft(dataset), VersionNumber(1, 0, 0))) == [NO_CHANGES]


@pytest.mark.django_db
def test_draft_without_own_rows_blocks_the_release():
    dataset = DatasetFactory()
    draft = create_draft(dataset, parent=_released(dataset, 1))

    assert _messages(release_problems(draft, VersionNumber(1, 1, 0))) == [NO_CHANGES]


@pytest.mark.django_db
def test_draft_with_metadata_rows_and_no_element_rows_blocks_the_release():
    dataset = DatasetFactory()
    draft = create_draft(dataset, parent=_released(dataset, 1))
    legacy_metadata_row(
        dataset=dataset,
        metadata_version=draft,
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
    )

    assert _messages(release_problems(draft, VersionNumber(1, 1, 0))) == [NO_CHANGES]


@pytest.mark.django_db
def test_draft_with_an_element_row_of_kind_has_changes():
    dataset = DatasetFactory()
    draft = create_draft(dataset, parent=_released(dataset, 1))
    _row_of_kind(draft, ChangeKind.MINOR)

    assert has_changes(draft)


@pytest.mark.django_db
def test_draft_whose_rows_all_have_kind_null_blocks_the_release():
    dataset = DatasetFactory()
    draft = create_draft(dataset, parent=_released(dataset, 1))
    _row_of_kind(draft, None)

    assert _messages(release_problems(draft, VersionNumber(1, 1, 0))) == [NO_CHANGES]


# Release: a failing check blocks it, and a passing draft is released.


@pytest.mark.django_db
def test_release_with_a_failing_check_releases_nothing():
    dataset = DatasetFactory()
    draft = create_draft(dataset, parent=_released(dataset, 1))
    before = list(Version.objects.filter(dataset=dataset).values_list("pk", "draft", "major", "minor", "patch"))

    with pytest.raises(ReleaseBlocked):
        release_draft(draft, VersionNumber(1, 1, 0), RELEASE_DATE, None)

    assert list(Version.objects.filter(dataset=dataset).values_list("pk", "draft", "major", "minor", "patch")) == before
    assert not Manifest.objects.filter(version=draft).exists()


@pytest.mark.django_db
def test_release_with_all_checks_passing_succeeds():
    version = _version(*BASIC)

    release_draft(version, VersionNumber(1, 0, 0), RELEASE_DATE, None)

    version.refresh_from_db()
    assert version.draft is False
    assert version.number == VersionNumber(1, 0, 0)


@pytest.mark.django_db
def test_structure_error_from_the_build_blocks_the_release_and_rolls_it_back():
    version = _version(*BASIC)
    error = {"code": "check", "index": 1, "key": "dataset", "message": "Klaida build"}

    with patch("vitrina.structure.spinta.check", return_value=[error]):
        with pytest.raises(ReleaseBlocked) as blocked:
            release_draft(version, VersionNumber(1, 0, 0), RELEASE_DATE, "Note")

    assert _messages(blocked.value.problems) == [STRUCTURE_ERRORS]
    version.refresh_from_db()
    assert version.draft is True
    assert version.released is None
    assert not Comment.objects.filter(
        type=Comment.STRUCTURE_ERROR, object_id=version.pk, content_type=ContentType.objects.get_for_model(Version)
    ).exists()


# The form shows the reason.


@pytest.mark.django_db
def test_form_shows_stale_manifest_reason(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = _version(*BASIC)
    Manifest.objects.update_or_create(version=version, defaults={"stale": True, "state": ManifestState.QUEUED})

    form = app.get(reverse("version-create", args=[version.dataset.pk, version.pk])).forms["version-form"]
    form["number"] = "1.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    resp = form.submit()

    assert resp.status_code == 200
    assert [str(error) for error in resp.context["form"].non_field_errors()] == [MANIFEST_BUSY]
    version.refresh_from_db()
    assert version.draft is True


@pytest.mark.django_db
def test_form_shows_the_unreleased_base_reason(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    information_system = _information_system()
    child = _child(information_system)
    draft = _draft_with_rows(child)
    pin_base(draft, open_root_draft(information_system))

    form = app.get(reverse("version-create", args=[child.pk, draft.pk])).forms["version-form"]
    form["number"] = "1.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    resp = form.submit()

    assert [str(error) for error in resp.context["form"].non_field_errors()] == [UNRELEASED_BASE]


@pytest.mark.django_db
def test_form_shows_no_changes_reason_for_an_empty_root_draft(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    draft = _empty_root_draft(dataset)

    form = app.get(reverse("version-create", args=[dataset.pk, draft.pk])).forms["version-form"]
    form["number"] = "1.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    resp = form.submit()

    assert [str(error) for error in resp.context["form"].non_field_errors()] == [NO_CHANGES]
    draft.refresh_from_db()
    assert draft.draft is True
