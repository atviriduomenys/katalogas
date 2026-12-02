import datetime

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from vitrina.classifiers.factories import ConceptFactory
from vitrina.datasets.factories import DatasetFactory, DCATResourceSubclassFactory
from vitrina.datasets.form_helpers import UAPI_CONCEPT_CODE
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from tests.structure.helpers import add_header_element
from tests.structure.test_release_checks import _row_of_kind
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.forms import ServiceVersionForm
from vitrina.structure.models import Manifest, ManifestState, ServiceMember, Version
from vitrina.structure.semver import VersionNumber
from vitrina.structure.services import (
    FrozenVersionError,
    ServiceMemberConflict,
    create_draft,
    discard_draft,
    join_service,
    release_draft,
    service_of,
)

RELEASE_DATE = timezone.make_aware(datetime.datetime.combine(datetime.date(2099, 1, 15), datetime.time.min))


def _released(dataset, major: int, minor: int = 0, patch: int = 0) -> Version:
    return VersionFactory(
        dataset=dataset,
        draft=False,
        status=VersionStatus.PRE_RELEASE,
        major=major,
        minor=minor,
        patch=patch,
    )


def _child(parent: Dataset, name: str = DCATResourceSubclass.DATASET, **kwargs) -> Dataset:
    """A dataset moved under `parent` in the MP_Node tree, reloaded so its path is current (as in test_base_pin)."""
    child = DatasetFactory(subclass=DCATResourceSubclassFactory(name=name), **kwargs)
    child.move(Dataset.objects.get(pk=parent.pk), "sorted-child")
    return Dataset.objects.get(pk=child.pk)


def _children_of(parent: Dataset, count: int) -> list[Dataset]:
    """Creates `count` children and reloads them: inserting a sibling moves the path of the others."""
    children = [_child(parent) for _ in range(count)]
    return [Dataset.objects.get(pk=child.pk) for child in children]


def _changed(draft: Version) -> None:
    """Gives the draft a change, so that it can be released."""
    add_header_element(draft, draft.dataset.name)
    _row_of_kind(draft, ChangeKind.PATCH, uuid="draft")


def _uapi_service() -> Dataset:
    return Dataset.objects.get(
        pk=DatasetFactory(
            subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.SERVICE),
            conforms_to=ConceptFactory(code=UAPI_CONCEPT_CODE),
        ).pk
    )


def _legacy_service() -> Dataset:
    return Dataset.objects.get(
        pk=DatasetFactory(subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.SERVICE)).pk
    )


def _member_rows(service_version: Version) -> list[tuple[int, int]]:
    return sorted(ServiceMember.objects.filter(service_version=service_version).values_list("object_id", "version_id"))


@pytest.mark.django_db
def test_service_of_is_the_uapi_parent_of_a_child_dataset():
    service = _uapi_service()
    child = _child(service)

    assert service_of(child) == service


@pytest.mark.django_db
def test_legacy_service_is_not_a_service_of_its_children():
    legacy = _legacy_service()
    child = _child(legacy)

    assert service_of(child) is None


@pytest.mark.django_db
def test_service_and_root_dataset_have_no_service():
    service = _uapi_service()

    assert service_of(service) is None
    assert service_of(DatasetFactory()) is None


@pytest.mark.django_db
def test_selecting_creates_service_draft_on_latest_release_with_dataset_as_member():
    service = _uapi_service()
    _released(service, 1, 0, 0)
    latest = _released(service, 2, 0, 0)
    child = _child(service)
    _released(child, 1, 0, 0)
    draft = create_draft(child)

    member = join_service(draft)

    service_draft = Version.objects.get(dataset=service, parent=latest, draft=True)
    assert member.service_version == service_draft
    assert member.version == draft
    assert member.object == child


@pytest.mark.django_db
def test_selecting_reuses_open_service_draft():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    first = create_draft(_child(service))
    second = create_draft(_child(service))

    join_service(first, released)
    join_service(second, released)

    service_drafts = Version.objects.filter(dataset=service, parent=released, draft=True)
    assert service_drafts.count() == 1
    assert _member_rows(service_drafts.get()) == sorted([(first.dataset_id, first.pk), (second.dataset_id, second.pk)])


@pytest.mark.django_db
def test_explicit_service_version_is_used():
    service = _uapi_service()
    older = _released(service, 1, 0, 0)
    _released(service, 2, 0, 0)
    draft = create_draft(_child(service))

    member = join_service(draft, older)

    assert member.service_version.parent == older


@pytest.mark.django_db
def test_no_released_service_version_joins_root_draft_created_when_missing():
    service = _uapi_service()
    Version.objects.filter(dataset=service, parent__isnull=True, draft=True).delete()
    draft = create_draft(_child(service))

    member = join_service(draft)

    assert member.service_version.parent is None
    assert member.service_version.draft
    assert member.service_version.dataset == service


@pytest.mark.django_db
def test_no_released_service_version_joins_existing_root_draft():
    service = _uapi_service()
    root = service.dataset_version.get()
    draft = create_draft(_child(service))

    member = join_service(draft)

    assert member.service_version == root


@pytest.mark.django_db
def test_explicit_service_version_must_be_released():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    service_draft = create_draft(service, released)
    draft = create_draft(_child(service))

    with pytest.raises(ValueError):
        join_service(draft, service_draft)


@pytest.mark.django_db
def test_explicit_service_version_must_belong_to_the_parent_service():
    service = _uapi_service()
    other = _released(_uapi_service(), 1, 0, 0)
    draft = create_draft(_child(service))

    with pytest.raises(ValueError):
        join_service(draft, other)
    assert not ServiceMember.objects.filter(version=draft).exists()


@pytest.mark.django_db
def test_dataset_outside_a_uapi_service_cannot_select():
    draft = create_draft(DatasetFactory())

    with pytest.raises(ValueError):
        join_service(draft)


@pytest.mark.django_db
def test_child_of_legacy_service_cannot_select():
    legacy = _legacy_service()
    draft = create_draft(_child(legacy))

    with pytest.raises(ValueError):
        join_service(draft)
    assert not ServiceMember.objects.exists()


@pytest.mark.django_db
def test_released_dataset_version_is_frozen():
    service = _uapi_service()
    released = _released(_child(service), 1, 0, 0)

    with pytest.raises(FrozenVersionError):
        join_service(released)


@pytest.mark.django_db
def test_replaces_the_copied_released_member_of_the_same_dataset():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    child = _child(service)
    copied = _released(child, 1, 0, 0)
    service_draft = create_draft(service, released)
    ServiceMember.objects.create(service_version=service_draft, version=copied, object=child)
    draft = create_draft(child, parent=copied)

    join_service(draft, released)

    assert _member_rows(service_draft) == [(child.pk, draft.pk)]


@pytest.mark.django_db
def test_second_draft_of_the_same_dataset_is_refused():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    child = _child(service)
    v1 = _released(child, 1, 0, 0)
    v2 = _released(child, 2, 0, 0)
    first = create_draft(child, parent=v1)
    second = create_draft(child, parent=v2)
    join_service(first, released)

    with pytest.raises(ServiceMemberConflict):
        join_service(second, released)

    assert _member_rows(Version.objects.get(dataset=service, parent=released, draft=True)) == [(child.pk, first.pk)]
    assert not ServiceMember.objects.filter(version=second).exists()


@pytest.mark.django_db
def test_adding_a_child_changes_no_open_service_draft():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    member_draft = create_draft(_child(service))
    join_service(member_draft, released)
    service_draft = Version.objects.get(dataset=service, parent=released, draft=True)
    Manifest.objects.create(version=service_draft, document={}, stale=False, state=ManifestState.DONE)
    rows_before = _member_rows(service_draft)

    create_draft(_child(service))

    assert _member_rows(service_draft) == rows_before
    assert Manifest.objects.get(version=service_draft).stale is False


@pytest.mark.django_db
def test_selecting_marks_service_manifest_stale():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    service_draft = create_draft(service, released)
    Manifest.objects.create(version=service_draft, document={}, stale=False, state=ManifestState.DONE)

    join_service(create_draft(_child(service)), released)

    assert Manifest.objects.get(version=service_draft).stale is True


@pytest.mark.django_db
def test_changing_selection_moves_the_member_and_gives_back_the_parent_member():
    service = _uapi_service()
    old_release = _released(service, 1, 0, 0)
    new_release = _released(service, 2, 0, 0)
    child = _child(service)
    parent_member = _released(child, 1, 0, 0)
    ServiceMember.objects.create(service_version=old_release, version=parent_member, object=child)
    draft = create_draft(child, parent=parent_member)
    join_service(draft, old_release)
    old_draft = Version.objects.get(dataset=service, parent=old_release, draft=True)

    join_service(draft, new_release)

    assert _member_rows(old_draft) == [(child.pk, parent_member.pk)]
    new_draft = Version.objects.get(dataset=service, parent=new_release, draft=True)
    assert _member_rows(new_draft) == [(child.pk, draft.pk)]


@pytest.mark.django_db
def test_member_is_unique_per_service_version_and_dataset():
    service = _uapi_service()
    service_draft = create_draft(service, _released(service, 1, 0, 0))
    child = _child(service)
    draft = create_draft(child)
    ServiceMember.objects.create(service_version=service_draft, version=draft, object=child)

    with pytest.raises(IntegrityError), transaction.atomic():
        ServiceMember.objects.create(service_version=service_draft, version=draft, object=child)


@pytest.mark.django_db
def test_form_offers_released_service_versions_with_latest_as_default():
    service = _uapi_service()
    _released(service, 1, 0, 0)
    latest = _released(service, 2, 0, 0)
    draft = create_draft(_child(service))

    form = ServiceVersionForm(draft)

    assert set(form.fields["service_version"].queryset) == set(Version.objects.filter(dataset=service, draft=False))
    assert form.fields["service_version"].initial == latest
    assert form.fields["service_version"].required


@pytest.mark.django_db
def test_form_without_released_service_version_selects_root_draft():
    service = _uapi_service()
    Version.objects.filter(dataset=service, parent__isnull=True, draft=True).delete()
    draft = create_draft(_child(service))

    form = ServiceVersionForm(draft, data={"service_version": ""})

    assert form.is_valid(), form.errors
    member = form.save()
    assert member.service_version.parent is None
    assert member.version == draft


@pytest.mark.django_db
def test_form_save_makes_the_draft_a_member():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    draft = create_draft(_child(service))

    form = ServiceVersionForm(draft, data={"service_version": released.pk})

    assert form.is_valid(), form.errors
    member = form.save()
    assert member.service_version.parent == released
    assert member.version == draft


@pytest.mark.django_db
def test_form_shows_error_when_another_draft_of_the_dataset_is_a_member():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    child = _child(service)
    v1 = _released(child, 1, 0, 0)
    v2 = _released(child, 2, 0, 0)
    first = create_draft(child, parent=v1)
    second = create_draft(child, parent=v2)
    join_service(first, released)

    form = ServiceVersionForm(second, data={"service_version": released.pk})

    assert not form.is_valid()
    assert "service_version" in form.errors
    assert not ServiceMember.objects.filter(version=second).exists()


@pytest.mark.django_db
def test_form_rejects_a_service_version_that_is_not_released():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    service_draft = create_draft(service, released)
    draft = create_draft(_child(service))

    form = ServiceVersionForm(draft, data={"service_version": service_draft.pk})

    assert not form.is_valid()
    assert "service_version" in form.errors


def _parent_members(service_version: Version, *children: tuple[Dataset, Version]) -> None:
    """Gives the released service version the released member `version` of each child (as a past release did)."""
    for child, version in children:
        ServiceMember.objects.create(service_version=service_version, version=version, object=child)


@pytest.mark.django_db
def test_new_service_draft_copies_every_member_of_its_parent():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    a, b = _children_of(service, 2)
    a_v1, b_v1 = _released(a, 1, 0, 0), _released(b, 1, 0, 0)
    _parent_members(released, (a, a_v1), (b, b_v1))

    service_draft = create_draft(service, released)

    assert _member_rows(service_draft) == sorted([(a.pk, a_v1.pk), (b.pk, b_v1.pk)])


@pytest.mark.django_db
def test_copied_member_is_replaced_by_the_selecting_draft_and_the_other_copy_stays():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    a, b = _children_of(service, 2)
    a_v1, b_v1 = _released(a, 1, 0, 0), _released(b, 1, 0, 0)
    _parent_members(released, (a, a_v1), (b, b_v1))
    a_draft = create_draft(a, parent=a_v1)

    join_service(a_draft, released)

    service_draft = Version.objects.get(dataset=service, parent=released, draft=True)
    assert _member_rows(service_draft) == sorted([(a.pk, a_draft.pk), (b.pk, b_v1.pk)])


@pytest.mark.django_db
def test_shared_service_draft_stays_draft_until_every_member_is_released():
    """The example in spec 5.7: A and B share the service draft on 1.1.0, A is released first."""
    service = _uapi_service()
    released = _released(service, 1, 1, 0)
    a, b = _children_of(service, 2)
    a_v1, b_v1 = _released(a, 1, 0, 0), _released(b, 1, 0, 0)
    _parent_members(released, (a, a_v1), (b, b_v1))
    a_draft, b_draft = create_draft(a, parent=a_v1), create_draft(b, parent=b_v1)

    join_service(a_draft, released)
    join_service(b_draft, released)

    service_draft = Version.objects.get(dataset=service, parent=released, draft=True)
    assert service_draft.label == "1.1.0 (Juodraštis)"
    assert _member_rows(service_draft) == sorted([(a.pk, a_draft.pk), (b.pk, b_draft.pk)])

    _changed(a_draft)
    release_draft(a_draft, VersionNumber(2, 0, 0), RELEASE_DATE, None)

    service_draft.refresh_from_db()
    assert service_draft.draft is True
    assert _member_rows(service_draft) == sorted([(a.pk, a_draft.pk), (b.pk, b_draft.pk)])
    assert ServiceMember.objects.get(service_version=service_draft, object=a).version.draft is False

    _changed(b_draft)
    release_draft(b_draft, VersionNumber(2, 0, 0), RELEASE_DATE, None)

    service_draft.refresh_from_db()
    assert service_draft.draft is True
    assert ServiceMember.objects.filter(service_version=service_draft, version__draft=True).count() == 0


@pytest.mark.django_db
def test_discarding_a_dataset_draft_gives_back_the_parent_member():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    child = _child(service)
    parent_member = _released(child, 1, 0, 0)
    _parent_members(released, (child, parent_member))
    draft = create_draft(child, parent=parent_member)
    join_service(draft, released)
    service_draft = Version.objects.get(dataset=service, parent=released, draft=True)

    discard_draft(draft)

    assert _member_rows(service_draft) == [(child.pk, parent_member.pk)]
    assert not Version.objects.filter(pk=draft.pk).exists()


@pytest.mark.django_db
def test_discarding_a_dataset_draft_without_a_parent_member_leaves_no_member():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    draft = create_draft(_child(service))
    join_service(draft, released)
    service_draft = Version.objects.get(dataset=service, parent=released, draft=True)

    discard_draft(draft)

    assert _member_rows(service_draft) == []
    assert not Version.objects.filter(pk=draft.pk).exists()


@pytest.mark.django_db
def test_discarding_a_dataset_draft_that_is_not_a_member_changes_nothing():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    member_draft = create_draft(_child(service))
    join_service(member_draft, released)
    service_draft = Version.objects.get(dataset=service, parent=released, draft=True)
    rows_before = _member_rows(service_draft)

    discard_draft(create_draft(_child(service)))

    assert _member_rows(service_draft) == rows_before


@pytest.mark.django_db
def test_reselecting_without_a_parent_member_leaves_the_old_draft_with_no_member():
    service = _uapi_service()
    old_release = _released(service, 1, 0, 0)
    new_release = _released(service, 2, 0, 0)
    draft = create_draft(_child(service))
    join_service(draft, old_release)
    old_draft = Version.objects.get(dataset=service, parent=old_release, draft=True)

    join_service(draft, new_release)

    assert _member_rows(old_draft) == []


@pytest.mark.django_db
def test_released_dataset_version_cannot_be_discarded():
    service = _uapi_service()
    version = _released(_child(service), 1, 0, 0)

    with pytest.raises(FrozenVersionError):
        discard_draft(version)
