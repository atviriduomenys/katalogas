import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction

from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Element, Prefix, Version, VersionElement
from vitrina.structure.services import added_in, broken_in, changed_in, deleted_in, element_of, origin_in

# Prefix is an existing table, so rows can point to real elements before tasks 26–35 create the children.
UUID = "a1b2c3"


@pytest.fixture
def element_type():
    return ContentType.objects.get_for_model(Prefix)


@pytest.fixture
def released():
    dataset = DatasetFactory()

    def make(major: int, minor: int = 0, patch: int = 0) -> Version:
        return VersionFactory(
            dataset=dataset,
            draft=False,
            status=VersionStatus.PRE_RELEASE,
            major=major,
            minor=minor,
            patch=patch,
        )

    return make


def _prefix(name: str) -> Prefix:
    return Prefix.objects.create(name=name, uri=f"http://example.com/{name}/")


def _row(
    version,
    element_type,
    uuid=UUID,
    current=None,
    previous=None,
    kind=None,
    change=None,
    origin=None,
    index=None,
) -> VersionElement:
    return VersionElement.objects.create(
        version=version,
        element_type=element_type,
        uuid=uuid,
        current_id=current.pk if current is not None else None,
        previous_id=previous.pk if previous is not None else None,
        kind=kind,
        change=change,
        origin=origin or version,
        index=index,
    )


# Schema


def test_element_is_abstract_and_has_no_table():
    assert Element._meta.abstract is True
    assert {f.name for f in Element._meta.get_fields()} == {"uuid", "name", "title", "description", "uri"}
    assert Element._meta.get_field("uuid").db_index is True


def test_version_element_indexes_cover_the_spec_columns():
    indexed = {tuple(index.fields) for index in VersionElement._meta.indexes}

    assert indexed == {("version",), ("element_type", "current_id"), ("element_type", "previous_id")}


# Constraints


@pytest.mark.django_db
def test_duplicate_uuid_in_one_version_is_rejected(released, element_type):
    version = released(1)
    _row(version, element_type, current=_prefix("a"))

    with pytest.raises(IntegrityError), transaction.atomic():
        _row(version, element_type, current=_prefix("b"))


@pytest.mark.django_db
def test_same_uuid_in_two_versions_is_allowed(released, element_type):
    a, b = _prefix("a"), _prefix("b")
    v1, v2 = released(1), released(1, 0, 1)
    _row(v1, element_type, current=a)
    _row(v2, element_type, current=b, previous=a, kind=ChangeKind.PATCH)

    assert VersionElement.objects.filter(uuid=UUID).count() == 2


@pytest.mark.django_db
def test_same_current_id_twice_in_one_version_is_rejected(released, element_type):
    version = released(1)
    prefix = _prefix("a")
    _row(version, element_type, current=prefix)

    with pytest.raises(IntegrityError), transaction.atomic():
        _row(version, element_type, uuid="other", current=prefix)


@pytest.mark.django_db
def test_same_previous_id_twice_in_one_version_is_rejected(released, element_type):
    version = released(1)
    old = _prefix("old")
    _row(version, element_type, current=_prefix("a"), previous=old, kind=ChangeKind.PATCH)

    with pytest.raises(IntegrityError), transaction.atomic():
        _row(version, element_type, uuid="other", current=_prefix("b"), previous=old, kind=ChangeKind.PATCH)


@pytest.mark.django_db
def test_same_id_in_another_version_is_allowed(released, element_type):
    prefix = _prefix("a")
    _row(released(1), element_type, current=prefix)
    _row(released(2), element_type, uuid="other", current=prefix)

    assert VersionElement.objects.filter(current_id=prefix.pk).count() == 2


@pytest.mark.django_db
def test_same_id_in_another_element_type_is_allowed(released, element_type):
    version = released(1)
    prefix = _prefix("a")
    _row(version, element_type, current=prefix)
    VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(Version),
        uuid="other",
        current_id=prefix.pk,
        origin=version,
    )

    assert VersionElement.objects.filter(version=version).count() == 2


@pytest.mark.django_db
def test_several_deleted_rows_in_one_version_are_allowed(released, element_type):
    version = released(2)
    _row(version, element_type, uuid="x", previous=_prefix("a"), kind=ChangeKind.MAJOR)
    _row(version, element_type, uuid="y", previous=_prefix("b"), kind=ChangeKind.MAJOR)

    assert VersionElement.objects.filter(version=version, current_id__isnull=True).count() == 2


@pytest.mark.django_db
def test_several_added_rows_in_one_version_are_allowed(released, element_type):
    version = released(1)
    _row(version, element_type, uuid="x", current=_prefix("a"))
    _row(version, element_type, uuid="y", current=_prefix("b"))

    assert VersionElement.objects.filter(version=version, previous_id__isnull=True).count() == 2


@pytest.mark.django_db
def test_generic_foreign_keys_resolve_to_the_element(released, element_type):
    version = released(1)
    new, old = _prefix("new"), _prefix("old")
    row = _row(
        version,
        element_type,
        current=new,
        previous=old,
        kind=ChangeKind.PATCH,
        change={"uri": {"old": old.uri, "new": new.uri}},
    )

    row.refresh_from_db()

    assert row.current == new
    assert row.previous == old


# Reading history (spec 6.2): one test per row of the table, for one uuid.


@pytest.mark.django_db
def test_elements_of_v(released, element_type):
    v1, v2 = released(1), released(1, 1, 0)
    a = _prefix("a")
    _row(v1, element_type, current=a, origin=v1, index=0)
    _row(v2, element_type, current=a, previous=a, origin=v1, index=0)  # unchanged: shares the row

    assert element_of(v1, UUID).current == a
    assert element_of(v2, UUID).current == a


@pytest.mark.django_db
def test_added_in_v(released, element_type):
    v1, v2 = released(1), released(1, 1, 0)
    a = _prefix("a")
    _row(v1, element_type, current=a, origin=v1)
    _row(v2, element_type, current=a, previous=a, origin=v1)

    assert added_in(v1, UUID) is not None
    assert added_in(v2, UUID) is None


@pytest.mark.django_db
def test_changed_in_v_gives_the_diff(released, element_type):
    v1, v2 = released(1), released(1, 1, 0)
    old, new = _prefix("old"), _prefix("new")
    change = {"title": {"old": "Miestas", "new": "Miesto pavadinimas"}}
    _row(v1, element_type, current=old, origin=v1)
    _row(v2, element_type, current=new, previous=old, kind=ChangeKind.MINOR, change=change, origin=v1)

    row = changed_in(v2, UUID)

    assert row is not None
    assert row.change == change
    assert row.kind == ChangeKind.MINOR
    assert changed_in(v1, UUID) is None


@pytest.mark.django_db
def test_changed_backward_incompatibly_in_v(released, element_type):
    v1, v2, v3 = released(1), released(2), released(2, 1, 0)
    a, b, c = _prefix("a"), _prefix("b"), _prefix("c")
    _row(v1, element_type, current=a, origin=v1)
    _row(v2, element_type, current=b, previous=a, kind=ChangeKind.MAJOR, change={}, origin=v2)
    _row(v3, element_type, current=c, previous=b, kind=ChangeKind.PATCH, change={}, origin=v2)

    assert broken_in(v2, UUID) is not None
    assert broken_in(v3, UUID) is None
    assert broken_in(v1, UUID) is None


@pytest.mark.django_db
def test_added_or_last_broken_in_or_before_v_is_the_origin(released, element_type):
    v1, v2, v3, v4 = released(1), released(1, 1, 0), released(2), released(2, 0, 1)
    a, b = _prefix("a"), _prefix("b")
    _row(v1, element_type, current=a, origin=v1)
    _row(v2, element_type, current=a, previous=a, origin=v1)
    _row(v3, element_type, current=b, previous=a, kind=ChangeKind.MAJOR, change={}, origin=v3)
    _row(v4, element_type, current=b, previous=b, origin=v3)

    assert origin_in(v1, UUID) == v1
    assert origin_in(v2, UUID) == v1
    assert origin_in(v3, UUID) == v3
    assert origin_in(v4, UUID) == v3


@pytest.mark.django_db
def test_deleted_in_v_is_the_row_with_no_current(released, element_type):
    v1, v2 = released(1), released(2)
    a = _prefix("a")
    _row(v1, element_type, current=a, origin=v1)
    _row(v2, element_type, previous=a, kind=ChangeKind.MAJOR, origin=v2)

    assert deleted_in(v2, UUID) is not None
    assert element_of(v2, UUID) is None
    assert deleted_in(v1, UUID) is None


@pytest.mark.django_db
def test_deleted_from_previous_major_is_held_only_by_first_version_of_new_major(released, element_type):
    v1, first_of_major_2, later = released(1), released(2), released(2, 1, 0)
    a = _prefix("a")
    _row(v1, element_type, current=a, origin=v1)
    _row(first_of_major_2, element_type, previous=a, kind=ChangeKind.MAJOR, origin=first_of_major_2)

    assert deleted_in(first_of_major_2, UUID) is not None
    assert deleted_in(later, UUID) is None
    assert not VersionElement.objects.filter(version=later, uuid=UUID).exists()
