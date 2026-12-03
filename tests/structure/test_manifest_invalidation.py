"""Stale marks that reach the versions which depend on a written version (spec 6.4, 6.5, 5.7, 5.8; task 47)."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType

from vitrina.datasets.factories import RelationFactory
from vitrina.datasets.models import DatasetRelation, Relation
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Manifest, ManifestState, ServiceMember, Prefix, Version, VersionElement
from vitrina.structure.release_checks import release_problems
from vitrina.structure.semver import VersionNumber
from vitrina.structure.services import add_relation, _mark_changed

MANIFEST_BUSY = "Juodraščio Manifest dar atnaujinamas. Palaukite, kol baigsis apdorojimas."


def _draft() -> Version:
    return VersionFactory(status=VersionStatus.DRAFT)


def _released() -> Version:
    return VersionFactory(status=VersionStatus.PRE_RELEASE, draft=False)


def _pin(holder: Version, target: Version) -> None:
    add_relation(holder, RelationFactory(name=Relation.DEPENDENCY), target.dataset, target_version=target)


def _pin_released(holder: Version, target: Version) -> None:
    """A pin of a released holder, which `add_relation` refuses: the row as a released version's import keeps it."""
    DatasetRelation.objects.create(
        relation=RelationFactory(name=Relation.DEPENDENCY),
        dataset=holder.dataset,
        part_of=target.dataset,
        version=holder,
        target_version=target,
    )


def _settle(*versions: Version) -> None:
    """Manifests that are done and not stale, made after the setup, so that the setup does not count."""
    for version in versions:
        Manifest.objects.update_or_create(version=version, defaults={"stale": False, "state": ManifestState.DONE})


def _stale(version: Version) -> bool:
    return Manifest.objects.get(version=version).stale


def _write(version: Version, uuid: str = "p-1") -> None:
    """A write to `version`: a new element row of its own, as the writers make it (the save runs the signals)."""
    prefix = Prefix.objects.create(name=uuid, uri=f"http://example.com/{uuid}/")
    VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(Prefix),
        uuid=uuid,
        name=prefix.name,
        current_id=prefix.pk,
        origin=version,
    )


def _service_draft_with(*members: Version) -> Version:
    """A service draft whose members are the drafts `members`, one dataset each."""
    service = VersionFactory(status=VersionStatus.DRAFT)
    for member in members:
        ServiceMember.objects.create(service_version=service, version=member, object=member.dataset)
    return service


@pytest.mark.django_db
def test_write_marks_every_version_that_reaches_it_through_pins():
    a, b, c = _draft(), _draft(), _draft()
    _pin(a, b)
    _pin(b, c)
    _settle(a, b, c)

    with patch("vitrina.structure.signals.schedule_manifest_job"):
        _write(c)

    assert _stale(c) is True
    assert _stale(b) is True
    assert _stale(a) is True


@pytest.mark.django_db
def test_write_in_a_pinning_version_marks_neither_dependency():
    a, b, c = _draft(), _draft(), _draft()
    _pin(a, b)
    _pin(b, c)
    _settle(a, b, c)

    with patch("vitrina.structure.signals.schedule_manifest_job"):
        _write(a)

    assert _stale(a) is True
    assert _stale(b) is False
    assert _stale(c) is False


@pytest.mark.django_db
def test_only_the_written_draft_gets_a_job():
    a, b, c = _draft(), _draft(), _draft()
    _pin(a, b)
    _pin(b, c)
    _settle(a, b, c)

    with patch("vitrina.structure.signals.schedule_manifest_job") as schedule:
        _write(c)

    schedule.assert_called_once_with(c.pk)


@pytest.mark.django_db
def test_write_marks_the_version_whose_base_it_is():
    information_system, holder = _draft(), _draft()
    holder.base = information_system
    holder.save(update_fields=["base"])
    _settle(holder, information_system)

    with patch("vitrina.structure.signals.schedule_manifest_job"):
        _write(information_system)

    assert _stale(holder) is True


@pytest.mark.django_db
def test_cycle_ends_and_marks_each_version_once():
    from vitrina.structure.manifest_build import reaching_version_ids

    b, c = _draft(), _draft()
    _pin(b, c)
    _pin(c, b)
    _settle(b, c)

    with patch("vitrina.structure.signals.schedule_manifest_job"):
        _write(c)

    assert reaching_version_ids({c.pk}) == {b.pk, c.pk}
    assert _stale(b) is True
    assert _stale(c) is True


@pytest.mark.django_db
def test_walk_takes_one_query_per_level(django_assert_num_queries):
    from vitrina.structure.manifest_build import reaching_version_ids

    a, b, c = _draft(), _draft(), _draft()
    _pin(a, b)
    _pin(b, c)

    # One query finds b, one finds a, one finds nothing more.
    with django_assert_num_queries(3):
        assert reaching_version_ids({c.pk}) == {a.pk, b.pk, c.pk}


@pytest.mark.django_db
def test_released_versions_are_not_marked_but_the_walk_goes_through_them():
    a, released, c = _draft(), _released(), _draft()
    _pin(a, released)
    _pin_released(released, c)
    _settle(a, released, c)

    with patch("vitrina.structure.signals.schedule_manifest_job"):
        _write(c)

    assert _stale(a) is True
    assert _stale(released) is False
    assert _stale(c) is True


@pytest.mark.django_db
def test_service_composite_of_each_service_version_the_member_belongs_to_is_marked():
    member = _draft()
    service_a, service_b = _service_draft_with(member), _service_draft_with(member)
    dependent = _draft()
    _pin(dependent, member)
    service_c = _service_draft_with(dependent)
    unrelated = _service_draft_with(_draft())
    _settle(member, dependent, service_a, service_b, service_c, unrelated)

    with patch("vitrina.structure.signals.schedule_manifest_job"):
        _write(member)

    assert _stale(service_a) is True
    assert _stale(service_b) is True
    assert _stale(service_c) is True
    assert _stale(unrelated) is False


@pytest.mark.django_db
def test_released_service_composite_is_not_marked():
    member = _draft()
    released_service = _released()
    ServiceMember.objects.create(service_version=released_service, version=member, object=member.dataset)
    _settle(member, released_service)

    with patch("vitrina.structure.signals.schedule_manifest_job"):
        _write(member)

    assert _stale(released_service) is False


@pytest.mark.django_db
def test_changed_version_marks_the_composites_of_its_services():
    member = _draft()
    service = _service_draft_with(member)
    _settle(member, service)

    with patch("vitrina.structure.manifest_build.schedule_manifest_job"):
        _mark_changed(member)

    assert _stale(service) is True


@pytest.mark.django_db
def test_release_check_reports_a_stale_mark_propagated_from_a_pin():
    holder, target = _draft(), _draft()
    _pin(holder, target)
    _settle(holder, target)

    with patch("vitrina.structure.signals.schedule_manifest_job"):
        _write(target)

    messages = [str(problem.message) for problem in release_problems(holder, VersionNumber(1, 0, 0))]
    assert MANIFEST_BUSY in messages
