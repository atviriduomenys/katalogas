import pytest

from vitrina.structure import AccessType, ChangeKind
from vitrina.structure.changes import diff, kind_of
from vitrina.structure.models import Metadata

MAJOR = ChangeKind.MAJOR
PATCH = ChangeKind.PATCH


def kind(field: str, old, new):
    return kind_of(diff({field: old}, {field: new}))


def test_diff_is_none_when_nothing_differs():
    row = {"name": "a", "title": "A", "type": "string", "required": False}

    assert diff(row, dict(row)) is None


def test_diff_lists_old_and_new_for_each_changed_field():
    previous = {"name": "miestas", "title": "Miestas", "type": "string", "description": None}
    current = {"name": "miestas", "title": "Miesto pavadinimas", "type": "integer", "description": None}

    assert diff(previous, current) == {
        "title": {"old": "Miestas", "new": "Miesto pavadinimas"},
        "type": {"old": "string", "new": "integer"},
    }


def test_diff_compares_title_and_description():
    assert diff({"title": "A", "description": None}, {"title": "B", "description": "x"}) == {
        "title": {"old": "A", "new": "B"},
        "description": {"old": None, "new": "x"},
    }


def test_diff_does_not_compare_identity_and_order():
    previous = {"uuid": "a", "index": 1, "title": "A"}
    current = {"uuid": "b", "index": 9, "title": "A"}

    assert diff(previous, current) is None


def test_index_only_change_gives_no_change_and_no_kind():
    change = diff({"name": "a", "index": 1}, {"name": "a", "index": 2})

    assert change is None
    assert kind_of(change) is None


def test_level_and_average_level_appear_in_change_as_implied_values():
    """Implied values are in `change` (spec 6.2, 6.9). They are not given fields, so they come with the implied map."""
    previous = {"title": "A"}
    current = {"title": "B"}

    assert diff(previous, current, {"level": 1, "average_level": 1}, {"level": 3, "average_level": 2}) == {
        "title": {"old": "A", "new": "B"},
        "implied.average_level": {"old": 1, "new": 2},
        "implied.level": {"old": 1, "new": 3},
    }


def test_parent_link_is_compared():
    change = diff({"model_uuid": "m1"}, {"model_uuid": "m2"})

    assert change == {"model_uuid": {"old": "m1", "new": "m2"}}


def test_kind_of_none_and_empty_change_are_none():
    assert kind_of(None) is None
    assert kind_of({}) is None


@pytest.mark.parametrize("field", ["name", "type", "type_args", "ref", "uri", "model_uuid", "enum_uuid", "param_uuid"])
def test_major_fields(field):
    assert kind(field, "old", "new") == MAJOR


@pytest.mark.parametrize(
    "field",
    ["title", "description", "source", "prepare", "eli", "status", "level_given", "access", "visibility"],
)
def test_patch_fields(field):
    assert kind(field, "old", "new") == PATCH


def test_field_not_listed_in_either_table_is_patch():
    assert kind("count", 1, 2) == PATCH


@pytest.mark.parametrize("field", ["model_uuid", "enum_uuid", "param_uuid"])
def test_parent_link_moved_to_another_parent_is_major(field):
    assert kind(field, "p1", "p2") == MAJOR


@pytest.mark.parametrize("field", ["model_uuid", "enum_uuid", "param_uuid"])
def test_parent_link_set_or_cleared_is_major(field):
    assert kind(field, None, "p1") == MAJOR
    assert kind(field, "p1", None) == MAJOR


def test_parent_link_change_keeps_old_and_new_in_change():
    change = diff({"model_uuid": "m1", "title": "A"}, {"model_uuid": "m2", "title": "A"})

    assert change == {"model_uuid": {"old": "m1", "new": "m2"}}
    assert kind_of(change) == MAJOR


@pytest.mark.parametrize("field", ["required", "unique"])
def test_becoming_true_is_major(field):
    assert kind(field, False, True) == MAJOR
    assert kind(field, None, True) == MAJOR


@pytest.mark.parametrize("field", ["required", "unique"])
def test_becoming_false_is_patch(field):
    assert kind(field, True, False) == PATCH
    assert kind(field, True, None) == PATCH


@pytest.mark.parametrize(
    "old, new",
    [
        (AccessType.OPEN, AccessType.PUBLIC),
        (AccessType.PUBLIC, AccessType.PROTECTED),
        (AccessType.PROTECTED, AccessType.PRIVATE),
        (AccessType.OPEN, AccessType.PRIVATE),
        (AccessType.PRIVATE, AccessType.PROTECTED),
        (AccessType.PROTECTED, AccessType.PUBLIC),
        (AccessType.PUBLIC, AccessType.OPEN),
    ],
)
def test_access_change_is_patch(old, new):
    assert kind("access", old, new) == PATCH


@pytest.mark.parametrize(
    "old, new",
    [
        (Metadata.VISIBILITY_PUBLIC, Metadata.PACKAGE),
        (Metadata.PACKAGE, Metadata.PROTECTED),
        (Metadata.PROTECTED, Metadata.PRIVATE),
        (Metadata.PRIVATE, Metadata.PROTECTED),
        (Metadata.PROTECTED, Metadata.PACKAGE),
        (Metadata.PACKAGE, Metadata.VISIBILITY_PUBLIC),
    ],
)
def test_visibility_change_is_patch(old, new):
    assert kind("visibility", old, new) == PATCH


def test_setting_or_clearing_access_is_patch():
    assert kind("access", None, AccessType.PRIVATE) == PATCH
    assert kind("access", AccessType.PUBLIC, None) == PATCH


def test_setting_or_clearing_visibility_is_patch():
    assert kind("visibility", None, Metadata.PRIVATE) == PATCH
    assert kind("visibility", Metadata.VISIBILITY_PUBLIC, None) == PATCH


def test_access_change_with_uri_change_is_major_and_lists_both():
    change = diff(
        {"access": AccessType.PUBLIC, "uri": "a", "title": "A"},
        {"access": AccessType.PRIVATE, "uri": "b", "title": "A"},
    )

    assert change == {
        "access": {"old": AccessType.PUBLIC, "new": AccessType.PRIVATE},
        "uri": {"old": "a", "new": "b"},
    }
    assert kind_of(change) == MAJOR


def test_visibility_change_with_uri_change_is_major_and_lists_both():
    change = diff(
        {"visibility": Metadata.VISIBILITY_PUBLIC, "uri": "a"},
        {"visibility": Metadata.PRIVATE, "uri": "b"},
    )

    assert change == {
        "visibility": {"old": Metadata.VISIBILITY_PUBLIC, "new": Metadata.PRIVATE},
        "uri": {"old": "a", "new": "b"},
    }
    assert kind_of(change) == MAJOR


def test_kind_is_highest_of_all_fields_in_change():
    change = diff(
        {"type": "string", "title": "Miestas"},
        {"type": "integer", "title": "Miesto pavadinimas"},
    )

    assert change == {
        "type": {"old": "string", "new": "integer"},
        "title": {"old": "Miestas", "new": "Miesto pavadinimas"},
    }
    assert kind_of(change) == MAJOR


def test_kind_is_patch_when_only_patch_fields_changed():
    change = diff({"title": "A", "source": "x"}, {"title": "B", "source": "y"})

    assert kind_of(change) == PATCH


def test_kind_is_null_exactly_when_change_is_null():
    assert kind_of(diff({"title": "A"}, {"title": "A"})) is None
    assert kind_of(diff({"title": "A"}, {"title": "B"})) == PATCH
