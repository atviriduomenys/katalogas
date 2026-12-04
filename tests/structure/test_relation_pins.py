import pytest
from django.db import IntegrityError, transaction

from vitrina.datasets.factories import DatasetFactory, DatasetRelationFactory, RelationFactory
from vitrina.datasets.models import DatasetRelation, Relation
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Version
from vitrina.structure.services import FrozenVersionError, add_relation, create_draft, pin_relation


def _released(dataset, major: int, minor: int, patch: int) -> Version:
    return VersionFactory(
        dataset=dataset,
        draft=False,
        status=VersionStatus.PRE_RELEASE,
        major=major,
        minor=minor,
        patch=patch,
    )


def _draft_of(dataset, parent: Version) -> Version:
    return create_draft(dataset, parent=parent)


@pytest.fixture
def dependency() -> Relation:
    return RelationFactory(name=Relation.DEPENDENCY)


@pytest.mark.django_db
def test_new_dependency_is_pinned_to_latest_released_target(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    _released(target, 1, 0, 0)
    latest = _released(target, 2, 0, 0)
    _released(target, 1, 9, 0)
    draft = _draft_of(holder, _released(holder, 1, 0, 0))

    row = add_relation(draft, dependency, target)

    assert row.version == draft
    assert row.dataset == holder
    assert row.part_of == target
    assert row.target_version == latest


@pytest.mark.django_db
def test_dependency_on_target_without_release_pins_its_open_draft(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    target_draft = create_draft(target)
    draft = create_draft(holder)

    row = add_relation(draft, dependency, target)

    assert row.target_version == target_draft


@pytest.mark.django_db
def test_latest_release_is_preferred_to_the_open_draft_of_the_target(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    release = _released(target, 1, 0, 0)
    create_draft(target, parent=release)
    draft = create_draft(holder)

    row = add_relation(draft, dependency, target)

    assert row.target_version == release


@pytest.mark.django_db
def test_user_can_pin_unreleased_target_version_by_hand(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    target_draft = create_draft(target)
    draft = create_draft(holder)
    row = add_relation(draft, dependency, target)

    pin_relation(row, target_draft)

    row.refresh_from_db()
    assert row.target_version == target_draft


@pytest.mark.django_db
def test_draft_may_pin_draft(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    target_draft = create_draft(target)
    draft = create_draft(holder)

    row = add_relation(draft, dependency, target, target_version=target_draft)

    assert row.target_version == target_draft


@pytest.mark.django_db
def test_same_relation_on_same_version_is_reused(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    draft = create_draft(holder)

    first = add_relation(draft, dependency, target)
    second = add_relation(draft, dependency, target)

    assert first == second
    assert DatasetRelation.objects.filter(version=draft).count() == 1


@pytest.mark.django_db
def test_reuse_keeps_existing_pin_unless_target_given(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    _released(target, 1, 0, 0)
    other = _released(target, 2, 0, 0)
    draft = create_draft(holder)
    row = add_relation(draft, dependency, target)
    older = _released(target, 1, 5, 0)

    assert add_relation(draft, dependency, target) == row
    row.refresh_from_db()
    assert row.target_version == other

    assert add_relation(draft, dependency, target, target_version=older) == row
    row.refresh_from_db()
    assert row.target_version == older


@pytest.mark.django_db
def test_same_relation_on_another_version_has_its_own_row(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    v1 = _released(holder, 1, 0, 0)
    v2 = _released(holder, 2, 0, 0)
    draft_on_v1 = _draft_of(holder, v1)
    draft_on_v2 = _draft_of(holder, v2)

    row_1 = add_relation(draft_on_v1, dependency, target)
    row_2 = add_relation(draft_on_v2, dependency, target)

    assert row_1 != row_2
    assert (row_1.version, row_2.version) == (draft_on_v1, draft_on_v2)


@pytest.mark.django_db
def test_information_system_relation_is_pinned(dependency):
    holder = DatasetFactory()
    other_is = DatasetFactory()
    released = _released(other_is, 1, 0, 0)
    relation = RelationFactory(name=Relation.RELATES_TO_INFORMATION_SYSTEM)
    draft = create_draft(holder)

    row = add_relation(draft, relation, other_is)

    assert row.target_version == released


@pytest.mark.django_db
def test_service_relation_has_no_pin():
    holder = DatasetFactory()
    service = DatasetFactory()
    relation = RelationFactory(name=Relation.SERVICE)
    draft = create_draft(holder)

    with pytest.raises(ValueError):
        add_relation(draft, relation, service)

    row = DatasetRelationFactory(relation=relation, dataset=holder, part_of=service)
    with pytest.raises(ValueError):
        pin_relation(row, _released(service, 1, 0, 0))
    assert row.version is None


@pytest.mark.django_db
def test_pin_must_be_a_version_of_the_target(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    draft = create_draft(holder)
    row = add_relation(draft, dependency, target)

    with pytest.raises(ValueError):
        pin_relation(row, _released(DatasetFactory(), 1, 0, 0))


@pytest.mark.django_db
def test_released_version_rejects_pin_to_draft(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    released = _released(holder, 1, 0, 0)
    released_target = _released(target, 1, 0, 0)
    target_draft = create_draft(target)
    row = DatasetRelationFactory(
        relation=dependency, dataset=holder, part_of=target, version=released, target_version=released_target
    )

    with pytest.raises(ValueError):
        pin_relation(row, target_draft)

    row.refresh_from_db()
    assert row.target_version == released_target


@pytest.mark.django_db
def test_released_version_pins_never_change(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    released = _released(holder, 1, 0, 0)
    old = _released(target, 1, 0, 0)
    new = _released(target, 2, 0, 0)
    row = DatasetRelationFactory(
        relation=dependency, dataset=holder, part_of=target, version=released, target_version=old
    )

    with pytest.raises(FrozenVersionError):
        pin_relation(row, new)

    row.refresh_from_db()
    assert row.target_version == old


@pytest.mark.django_db
def test_no_relation_is_added_to_released_version(dependency):
    holder = DatasetFactory()
    released = _released(holder, 1, 0, 0)

    with pytest.raises(FrozenVersionError):
        add_relation(released, dependency, DatasetFactory())

    assert not DatasetRelation.objects.filter(version=released).exists()


@pytest.mark.django_db
def test_relation_without_version_cannot_be_pinned(dependency):
    row = DatasetRelationFactory(relation=dependency)

    with pytest.raises(ValueError):
        pin_relation(row, _released(row.part_of, 1, 0, 0))


@pytest.mark.django_db
def test_clearing_a_pin_leaves_reference_unresolved(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    _released(target, 1, 0, 0)
    draft = create_draft(holder)
    row = add_relation(draft, dependency, target)

    pin_relation(row, None)

    row.refresh_from_db()
    assert row.target_version is None


@pytest.mark.django_db
def test_one_row_per_relation_per_version_in_database(dependency):
    holder = DatasetFactory()
    target = DatasetFactory()
    draft = create_draft(holder)
    DatasetRelation.objects.create(version=draft, relation=dependency, dataset=holder, part_of=target)

    with pytest.raises(IntegrityError), transaction.atomic():
        DatasetRelation.objects.create(version=draft, relation=dependency, dataset=holder, part_of=target)
