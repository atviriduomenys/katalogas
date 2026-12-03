"""The composite of a UAPI service version: the Manifest of each member, merged in tree order, cached at release (spec 6.5, 6.10)."""

from __future__ import annotations

import datetime
from unittest.mock import patch

import pytest
from django.utils import timezone

from tests.structure.helpers import add_header_element
from tests.structure.test_manifest_dependencies import GROUP, HEADER, PREFIXES, _dataset, _import, _pin
from tests.structure.test_service_membership import _child, _parent_members, _released, _uapi_service
from vitrina.datasets.models import Dataset
from vitrina.structure import VersionStatus
from vitrina.structure.composite import composite_of, member_order
from vitrina.structure.models import Manifest, ManifestState, Version
from vitrina.structure.semver import VersionNumber
from vitrina.structure.services import create_draft, release_draft

RELEASE_DATE = timezone.make_aware(datetime.datetime.combine(datetime.date(2099, 1, 15), datetime.time.min))


def _members(service: Dataset, *names: str) -> list[Dataset]:
    """Children of `service` named under it, reloaded after the last one is inserted (their paths move)."""
    children = [_child(service, metadata=f"{service.name}/{name}") for name in names]
    return [Dataset.objects.get(pk=child.pk) for child in children]


@pytest.fixture
def released_service() -> tuple[Version, list[Version]]:
    """A released service 1.0.0 with members A and B (released 1.0.0), each with one header element.

    Returns the released service version and the member versions in tree order.
    """
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    a, b = _members(service, "a", "b")
    a_v1 = _released(a, 1, 0, 0)
    b_v1 = _released(b, 1, 0, 0)
    add_header_element(a_v1, a.name)
    add_header_element(b_v1, b.name)
    _parent_members(released, (a, a_v1), (b, b_v1))
    return released, [a_v1, b_v1]


def _release_service(service_version: Version, number: VersionNumber) -> Version:
    """Releases the service draft `service_version`, after its members are released."""
    return release_draft(service_version, number, RELEASE_DATE, None)


# The order of the members: the place of their datasets in the tree (spec 6.10).


@pytest.mark.django_db
def test_members_are_in_the_tree_order_of_their_datasets(released_service):
    released, _members = released_service
    service_draft = create_draft(released.dataset, released)

    members = member_order(service_draft)

    service = Dataset.objects.get(pk=released.dataset_id)
    assert [member.object.pk for member in members] == [child.pk for child in service.get_children()]


@pytest.mark.django_db
def test_composite_has_each_member_dataset_in_tree_order(released_service):
    released, (a_v1, b_v1) = released_service
    service_draft = create_draft(released.dataset, released)

    composite = composite_of(service_draft)

    a_header, b_header = (_composite_header(member) for member in (a_v1, b_v1))
    assert composite["dataset"][a_header]["index"] < composite["dataset"][b_header]["index"]


def _header_path(version: Version) -> str:
    """The path of the dataset header of `version` in its own Manifest."""
    return next(iter(Manifest.objects.get(version=version).document["dataset"]))


def _composite_header(version: Version) -> str:
    """The path of the dataset header of `version` in the composite: a released member has no major there (D-111)."""
    return _header_path(version).removesuffix(f"/{version.major}")


# The cache: a released service version keeps its composite.


@pytest.mark.django_db
def test_released_service_caches_its_composite(released_service):
    released, _members = released_service
    service_draft = create_draft(released.dataset, released)
    draft_composite = composite_of(service_draft)

    _release_service(service_draft, VersionNumber(2, 0, 0))

    manifest = Manifest.objects.get(version=service_draft)
    assert manifest.state == ManifestState.DONE
    assert manifest.stale is False
    assert manifest.document == draft_composite


@pytest.mark.django_db
def test_cached_composite_is_returned_without_rebuilding(released_service):
    released, _members = released_service
    service_draft = create_draft(released.dataset, released)
    _release_service(service_draft, VersionNumber(2, 0, 0))
    cached = Manifest.objects.get(version=service_draft).document

    with patch("vitrina.structure.composite.build_composite", side_effect=AssertionError("rebuilt")) as build:
        composite = composite_of(service_draft)

    build.assert_not_called()
    assert composite == cached


@pytest.mark.django_db
def test_composite_of_a_draft_is_built_and_not_cached(released_service):
    released, _members = released_service
    service_draft = create_draft(released.dataset, released)

    composite = composite_of(service_draft)

    assert composite
    assert not Manifest.objects.filter(version=service_draft, stale=False, document__isnull=False).exists()


@pytest.mark.django_db
def test_new_draft_of_a_released_service_does_not_copy_its_composite_as_current(released_service):
    released, _members = released_service
    service_draft = create_draft(released.dataset, released)
    _release_service(service_draft, VersionNumber(2, 0, 0))

    next_draft = create_draft(released.dataset, service_draft)

    assert not Manifest.objects.filter(version=next_draft, stale=False).exists()


# A member that references a dataset which another member holds (spec 6.10, D-115): the dataset appears once, with its
# own rows and indexes, in either member order.

REFERENCING_CSV = (
    HEADER
    + f",{GROUP}a,,,,,,,,,,,,,,,,A,\n"
    + PREFIXES
    + ",,,,Office,,,id,,,,,,,,,,\n"
    + ",,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifier,\n"
    + ",,,,,region,ref,/datasets/gov/dep/b/Region,,,,4,,,open,,,Region,\n"
)
HELD_CSV = (
    HEADER
    + f",{GROUP}b,,,,,,,,,,,,,,,,B,\n"
    + PREFIXES
    + ",,,,Region,,,id,,,,,,,,,,\n"
    + ",,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifier,\n"
)


def _members_in_order(service: Dataset, first: str) -> dict[str, Dataset]:
    """The datasets `a` and `b` as children of `service`, with `first` placed first in the tree."""
    datasets = {name: _dataset(f"{GROUP}{name}") for name in ("a", "b")}
    second = "b" if first == "a" else "a"
    for name in (first, second):
        datasets[name].move(Dataset.objects.get(pk=service.pk), "sorted-child")
    return {name: Dataset.objects.get(pk=dataset.pk) for name, dataset in datasets.items()}


@pytest.mark.django_db
@pytest.mark.parametrize("first", ["a", "b"])
def test_dataset_held_by_one_member_and_referenced_by_another_appears_once_with_its_rows(first):
    service = _uapi_service()
    members = _members_in_order(service, first)
    held = _import(members["b"], HELD_CSV)
    # B is released (its header is named with its major, 6.10); the released Manifest is built now.
    Version.objects.filter(pk=held.pk).update(draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    Manifest.objects.filter(version=held).delete()
    referencing = _import(members["a"], REFERENCING_CSV)
    _pin(referencing, held)
    service_draft = create_draft(service)
    _parent_members(service_draft, (members["a"], referencing), (members["b"], held))

    composite = composite_of(service_draft)
    assert [member.object.pk for member in member_order(service_draft)] == [
        members[first].pk,
        members["b" if first == "a" else "a"].pk,
    ]

    region = f"{GROUP}b/Region"
    assert [path for path in composite["model"] if path.endswith("/Region")] == [region]
    assert f"{region}/id" in composite["property"]
    # Spinta numbers the merged rows, so the own rows keep an index, unique in the composite.
    indexes = [
        row["index"]
        for type_, rows in composite.items()
        if type_ not in ("spinta", "manifest")
        for row in rows.values()
    ]
    assert None not in indexes
    assert len(indexes) == len(set(indexes))


@pytest.mark.django_db
def test_dependency_that_no_member_holds_stays_once():
    service = _uapi_service()
    members = _members_in_order(service, "a")
    other = _dataset(f"{GROUP}c")
    other_draft = _import(
        other,
        HEADER
        + f",{GROUP}c,,,,,,,,,,,,,,,,C,\n"
        + PREFIXES
        + ",,,,Person,,,id,,,,,,,,,,\n"
        + ",,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifier,\n",
    )
    referencing = _import(
        members["a"],
        REFERENCING_CSV + ",,,,,person,ref,/datasets/gov/dep/c/Person,,,,4,,,open,,,Person,\n",
    )
    _pin(referencing, other_draft)
    service_draft = create_draft(service)
    _parent_members(service_draft, (members["a"], referencing))

    composite = composite_of(service_draft)

    assert [path for path in composite["model"] if path.endswith("/Person")] == [f"{GROUP}c/Person"]
