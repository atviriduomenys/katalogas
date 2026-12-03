"""Release of a UAPI service draft: its three checks, the number rules, and the form (spec 5.4, 5.7, 6.7, 6.9)."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone
from django_webtest import DjangoTestApp

from tests.structure.helpers import add_header_element
from tests.structure.test_release_checks import _messages, _row_of_kind
from tests.structure.test_service_membership import (
    _child,
    _changed,
    _member_rows,
    _parent_members,
    _released,
    _uapi_service,
)
from vitrina.datasets.factories import DatasetFactory, RelationFactory
from vitrina.datasets.models import Dataset, DatasetRelation, Relation
from vitrina.structure import ChangeKind
from vitrina.structure.models import Manifest, Version, VersionElement
from vitrina.structure.release_checks import release_problems
from vitrina.structure.semver import VersionNumber, parse_version_number
from vitrina.structure.services import create_draft, join_service, release_draft
from vitrina.users.factories import UserFactory

RELEASE_DATE = timezone.make_aware(datetime.datetime.combine(datetime.date(2099, 1, 15), datetime.time.min))
NO_MEMBERS = "Paslaugos versijoje nėra nei vieno duomenų rinkinio."
MEMBER_DRAFT = "Duomenų rinkinio %s versija yra juodraštis."
NO_NUMBER = "Priklausomas duomenų rinkinys %s neturi išleistos versijos su numeriu."
NUMBER_TAKEN = "Tokia versija jau išleista."
CONFLICT = "Duomenų rinkinys %s pasiekiamas skirtingomis versijomis: %s ir %s."


def _members(service: Dataset, *names: str) -> list[Dataset]:
    """Children of `service` named under it, reloaded after the last one is inserted (their paths move)."""
    children = [_child(service, metadata=f"{service.name}/{name}") for name in names]
    return [Dataset.objects.get(pk=child.pk) for child in children]


def _released_service_with_member() -> tuple[Version, Version]:
    """A service draft on the released service 1.0.0, whose one member is a released version (copied from the parent).

    Returns the service draft and the member's version.
    """
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    (child,) = _members(service, "member")
    child_version = _released(child, 1, 0, 0)
    add_header_element(child_version, child.name)
    _parent_members(released, (child, child_version))
    return create_draft(service, released), child_version


def _service_draft_with_draft_member() -> tuple[Version, Version]:
    """A service draft whose only member is the root draft of a new dataset."""
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    member_draft = create_draft(_child(service))
    join_service(member_draft, released)
    return Version.objects.get(dataset=service, parent=released, draft=True), member_draft


def _problems(service_draft: Version, number: str) -> list[str]:
    return _messages(release_problems(service_draft, parse_version_number(number)))


# Rule 1: at least one member.


@pytest.mark.django_db
def test_service_draft_without_members_blocks_the_release():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    service_draft = create_draft(service, released)

    assert _problems(service_draft, "2.0.0") == [NO_MEMBERS]


@pytest.mark.django_db
def test_root_service_draft_without_members_blocks_the_release():
    service_draft = create_draft(_uapi_service())

    assert _problems(service_draft, "1.0.0") == [NO_MEMBERS]


# Rule 2: no member is a draft.


@pytest.mark.django_db
def test_draft_member_blocks_the_release_and_names_the_member():
    service_draft, member_draft = _service_draft_with_draft_member()

    assert _problems(service_draft, "2.0.0") == [MEMBER_DRAFT % member_draft.dataset.title]


@pytest.mark.django_db
def test_released_members_do_not_block_the_release():
    service_draft, _child_version = _released_service_with_member()

    assert _problems(service_draft, "2.0.0") == []


# Rule 3: every dataset the members reach through pins has a version number. A root draft has none.


@pytest.fixture
def dependency() -> Relation:
    return RelationFactory(name=Relation.DEPENDENCY)


def _pin_released_member(member: Version, dependency: Relation, target: Version) -> None:
    """A pin of a released member to `target`, written directly: `add_relation` refuses a pin on a released version."""
    DatasetRelation.objects.create(
        relation=dependency, dataset=member.dataset, part_of=target.dataset, version=member, target_version=target
    )


@pytest.mark.django_db
def test_root_draft_of_a_pinned_dataset_blocks_the_release(dependency):
    service_draft, child_version = _released_service_with_member()
    root_draft = create_draft(DatasetFactory())
    _pin_released_member(child_version, dependency, root_draft)

    assert _problems(service_draft, "2.0.0") == [NO_NUMBER % root_draft.dataset.title]


@pytest.mark.django_db
def test_draft_of_a_pinned_dataset_blocks_the_release(dependency):
    service_draft, child_version = _released_service_with_member()
    part_of = DatasetFactory()
    pinned_draft = create_draft(part_of, parent=_released(part_of, 1, 0, 0))
    _pin_released_member(child_version, dependency, pinned_draft)

    assert _problems(service_draft, "2.0.0") == [NO_NUMBER % part_of.title]


@pytest.mark.django_db
def test_released_pinned_dataset_does_not_block_the_release(dependency):
    service_draft, child_version = _released_service_with_member()
    part_of = DatasetFactory()
    _pin_released_member(child_version, dependency, _released(part_of, 1, 0, 0))

    assert _problems(service_draft, "2.0.0") == []


# Rule 4: the members reach one version of each dataset. A conflict names both versions (spec 6.10, D-117).


@pytest.mark.django_db
def test_member_reached_at_two_versions_blocks_the_release(dependency):
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    a, b = _members(service, "a", "b")
    a_v1, b_v1, b_v2 = _released(a, 1, 0, 0), _released(b, 1, 0, 0), _released(b, 2, 0, 0)
    _pin_released_member(a_v1, dependency, b_v1)
    _parent_members(released, (a, a_v1), (b, b_v2))
    service_draft = create_draft(service, released)

    assert _problems(service_draft, "3.0.0") == [CONFLICT % (b.title, "1.0.0", "2.0.0")]


@pytest.mark.django_db
def test_non_member_reached_at_two_versions_blocks_the_release(dependency):
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    a, b = _members(service, "a", "b")
    a_v1, b_v1 = _released(a, 1, 0, 0), _released(b, 1, 0, 0)
    part_of = DatasetFactory()
    _pin_released_member(a_v1, dependency, _released(part_of, 1, 0, 0))
    _pin_released_member(b_v1, dependency, _released(part_of, 2, 0, 0))
    _parent_members(released, (a, a_v1), (b, b_v1))
    service_draft = create_draft(service, released)

    assert _problems(service_draft, "2.0.0") == [CONFLICT % (part_of.title, "1.0.0", "2.0.0")]


@pytest.mark.django_db
def test_dataset_reached_at_one_version_by_two_members_does_not_block(dependency):
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    a, b = _members(service, "a", "b")
    a_v1, b_v1 = _released(a, 1, 0, 0), _released(b, 1, 0, 0)
    part_of = DatasetFactory()
    shared = _released(part_of, 1, 0, 0)
    _pin_released_member(a_v1, dependency, shared)
    _pin_released_member(b_v1, dependency, shared)
    _parent_members(released, (a, a_v1), (b, b_v1))
    service_draft = create_draft(service, released)

    assert _problems(service_draft, "2.0.0") == []


# The number rules of task 18 apply to a service. The kind-based checks do not (spec 5.7, 6.7).


@pytest.mark.django_db
def test_taken_service_number_is_a_problem_on_the_number_field():
    service_draft, _child_version = _released_service_with_member()
    _released(service_draft.dataset, 2, 0, 0)

    problems = release_problems(service_draft, VersionNumber(2, 0, 0))

    assert [(problem.field, str(problem.message)) for problem in problems] == [("number", NUMBER_TAKEN)]


@pytest.mark.django_db
def test_service_number_has_no_minimum_from_its_members():
    """A member with a MAJOR change does not raise the service's minimum: the service has no element rows (spec 5.7)."""
    service_draft, child_version = _released_service_with_member()
    _row_of_kind(child_version, ChangeKind.MAJOR, uuid="major")

    assert _problems(service_draft, "1.0.1") == []


@pytest.mark.django_db
def test_service_draft_without_element_rows_has_no_change_check():
    service_draft, _child_version = _released_service_with_member()

    assert not VersionElement.objects.filter(version=service_draft).exists()
    assert _problems(service_draft, "2.0.0") == []


# The example of spec 5.7: members A v2 and B v2 at release.


@pytest.mark.django_db
def test_members_a_v2_and_b_v2_release_the_service():
    service = _uapi_service()
    released = _released(service, 1, 1, 0)
    a, b = _members(service, "a", "b")
    a_v1, b_v1 = _released(a, 1, 0, 0), _released(b, 1, 0, 0)
    _parent_members(released, (a, a_v1), (b, b_v1))
    a_draft, b_draft = create_draft(a, parent=a_v1), create_draft(b, parent=b_v1)
    join_service(a_draft, released)
    join_service(b_draft, released)
    service_draft = Version.objects.get(dataset=service, parent=released, draft=True)
    _changed(a_draft)
    _changed(b_draft)

    release_draft(a_draft, VersionNumber(2, 0, 0), RELEASE_DATE, None)
    assert _problems(service_draft, "2.0.0") == [MEMBER_DRAFT % b.title]

    release_draft(b_draft, VersionNumber(2, 0, 0), RELEASE_DATE, None)
    assert _problems(service_draft, "2.0.0") == []

    release_draft(service_draft, VersionNumber(2, 0, 0), RELEASE_DATE, None)

    service_draft.refresh_from_db()
    assert service_draft.draft is False
    assert service_draft.number == VersionNumber(2, 0, 0)
    assert _member_rows(service_draft) == sorted([(a.pk, a_draft.pk), (b.pk, b_draft.pk)])


@pytest.mark.django_db
def test_service_release_builds_and_caches_its_composite():
    service_draft, _child_version = _released_service_with_member()

    release_draft(service_draft, VersionNumber(2, 0, 0), RELEASE_DATE, None)

    manifest = Manifest.objects.get(version=service_draft)
    assert manifest.stale is False
    assert manifest.document is not None


# The form shows each problem.


@pytest.mark.django_db
def test_form_shows_the_no_members_reason(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    service = _uapi_service()
    service_draft = create_draft(service, _released(service, 1, 0, 0))

    form = app.get(reverse("version-create", args=[service.pk, service_draft.pk])).forms["version-form"]
    form["number"] = "2.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    resp = form.submit()

    assert [str(error) for error in resp.context["form"].non_field_errors()] == [NO_MEMBERS]
    service_draft.refresh_from_db()
    assert service_draft.draft is True


@pytest.mark.django_db
def test_form_shows_the_draft_member_reason(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    service_draft, member_draft = _service_draft_with_draft_member()

    form = app.get(reverse("version-create", args=[service_draft.dataset.pk, service_draft.pk])).forms["version-form"]
    form["number"] = "2.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    resp = form.submit()

    assert [str(error) for error in resp.context["form"].non_field_errors()] == [
        MEMBER_DRAFT % member_draft.dataset.title
    ]
