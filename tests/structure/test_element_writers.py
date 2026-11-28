"""Writers of draft elements: copy on write, change and kind, origin, delete, reorder, orphan cleanup (spec 6.3, 6.7).

`Prefix` stands in for an element table, as in test_version_element.py, until tasks 26-35 create the children. Its
content fields are `name` and `uri` (MAJOR: a rename and a `uri` change) and the generic link `object_id`, which is not
in the MAJOR list, so a change of it is PATCH. `uri` is NOT NULL, so it stands in for the text columns.
"""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command

from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Manifest, Prefix, Version, VersionElement
from vitrina.structure.services import (
    FrozenVersionError,
    add_element,
    delete_element,
    edit_element,
    element_models,
    remove_orphan_variations,
    reorder,
)

UUID = "a1b2c3"
URI = "http://example.com/a/"
OTHER_URI = "http://example.com/other/"


@pytest.fixture
def dataset():
    return DatasetFactory()


@pytest.fixture
def released(dataset):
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


@pytest.fixture
def draft(dataset):
    def make(parent: Version) -> Version:
        return VersionFactory(
            dataset=dataset,
            parent=parent,
            draft=True,
            status=VersionStatus.DRAFT,
            major=parent.major,
            minor=parent.minor,
            patch=parent.patch,
        )

    return make


def _prefix(name: str = "a", uri: str = URI) -> Prefix:
    return Prefix.objects.create(name=name, uri=uri)


def _row(version, element, previous=None, origin=None, index=0, uuid=UUID, kind=None) -> VersionElement:
    return VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(Prefix),
        uuid=uuid,
        current_id=element.pk if element is not None else None,
        previous_id=previous.pk if previous is not None else None,
        kind=kind,
        origin=origin or version,
        index=index,
    )


def _released_with_element(released) -> tuple[Version, Prefix]:
    """Released 1.0.0 with one element, which it added (origin is itself)."""
    parent = released(1)
    element = _prefix()
    _row(parent, element)
    return parent, element


def _shared_draft(draft, parent: Version, element: Prefix) -> Version:
    """A draft whose row shares the parent's variation, as a new draft does (task 23)."""
    child = draft(parent)
    _row(child, element, previous=element, origin=parent)
    return child


def _draft_row(draft: Version) -> VersionElement:
    return VersionElement.objects.get(version=draft, uuid=UUID)


# Guard


@pytest.mark.django_db
def test_writers_reject_a_released_version(released):
    parent, _element = _released_with_element(released)

    with pytest.raises(FrozenVersionError):
        edit_element(parent, UUID, {"name": "x"})
    with pytest.raises(FrozenVersionError):
        delete_element(parent, UUID)
    with pytest.raises(FrozenVersionError):
        reorder(parent, UUID, 3)
    with pytest.raises(FrozenVersionError):
        add_element(parent, Prefix, {"name": "x", "uri": OTHER_URI}, element_uuid="new")


# Copy on write


@pytest.mark.django_db
def test_first_edit_forks_a_variation_shared_with_the_parent(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)

    edit_element(child, UUID, {"uri": OTHER_URI})

    forked = _draft_row(child).current
    assert forked.pk != element.pk
    assert forked.uri == OTHER_URI
    element.refresh_from_db()
    assert element.uri == URI
    assert VersionElement.objects.get(version=parent, uuid=UUID).current == element


@pytest.mark.django_db
def test_edit_is_in_place_when_only_the_draft_holds_the_variation(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)
    edit_element(child, UUID, {"uri": OTHER_URI})
    forked_pk = _draft_row(child).current_id

    edit_element(child, UUID, {"object_id": 7})

    assert _draft_row(child).current_id == forked_pk
    assert Prefix.objects.get(pk=forked_pk).object_id == 7
    assert Prefix.objects.count() == 2


@pytest.mark.django_db
def test_edit_with_equal_values_forks_nothing(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)

    edit_element(child, UUID, {"name": "a", "uri": URI})

    assert _draft_row(child).current_id == element.pk
    assert Prefix.objects.count() == 1


# Change and kind


@pytest.mark.django_db
def test_a_change_lists_each_changed_field_with_old_and_new(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)

    row = edit_element(child, UUID, {"object_id": 7})

    assert row.change == {"object_id": {"old": None, "new": 7}}
    assert row.kind == ChangeKind.PATCH


@pytest.mark.django_db
def test_a_uri_change_is_major(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)

    row = edit_element(child, UUID, {"uri": OTHER_URI})

    assert row.change == {"uri": {"old": URI, "new": OTHER_URI}}
    assert row.kind == ChangeKind.MAJOR


@pytest.mark.django_db
def test_a_field_set_back_to_the_parent_value_leaves_change(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)
    edit_element(child, UUID, {"object_id": 7})

    row = edit_element(child, UUID, {"object_id": None})

    assert row.change is None
    assert row.kind is None


@pytest.mark.django_db
def test_a_null_text_is_stored_as_empty_and_gives_no_change(released, draft):
    parent = released(1)
    element = _prefix(uri="")
    _row(parent, element)
    child = _shared_draft(draft, parent, element)

    row = edit_element(child, UUID, {"uri": None})

    assert row.current.uri == ""
    assert row.change is None
    assert row.kind is None


@pytest.mark.django_db
def test_an_unknown_field_is_rejected(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)

    with pytest.raises(ValueError):
        edit_element(child, UUID, {"no_such_field": 1})


@pytest.mark.django_db
def test_writes_mark_the_draft_manifest_stale(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)
    Manifest.objects.create(version=child, document={}, spinta_version="x", stale=False)

    edit_element(child, UUID, {"object_id": 7})

    assert Manifest.objects.get(version=child).stale is True


# Origin


@pytest.mark.django_db
def test_an_added_element_is_minor_with_origin_the_draft(released, draft):
    parent = released(1)
    child = draft(parent)

    row = add_element(child, Prefix, {"name": "new", "uri": OTHER_URI}, index=0, element_uuid="new")

    assert row.previous is None
    assert row.kind == ChangeKind.MINOR
    assert row.change is None
    assert row.origin == child
    assert row.current.name == "new"


@pytest.mark.django_db
def test_a_major_change_sets_origin_to_the_draft(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)

    row = edit_element(child, UUID, {"uri": OTHER_URI})

    assert row.origin == child


@pytest.mark.django_db
def test_a_patch_keeps_the_parent_origin(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)

    row = edit_element(child, UUID, {"object_id": 7})

    assert row.kind == ChangeKind.PATCH
    assert row.origin == parent


@pytest.mark.django_db
def test_a_patch_after_a_major_change_keeps_the_draft_origin(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)
    edit_element(child, UUID, {"uri": OTHER_URI})

    row = edit_element(child, UUID, {"object_id": 7})

    assert row.kind == ChangeKind.MAJOR
    assert row.origin == child


@pytest.mark.django_db
def test_an_edit_back_to_the_parent_value_restores_the_parent_origin(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)
    edit_element(child, UUID, {"uri": OTHER_URI})

    row = edit_element(child, UUID, {"uri": URI})

    assert row.kind is None
    assert row.origin == parent


# Delete


@pytest.mark.django_db
def test_delete_sets_the_deletion_fields_and_keeps_previous(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)
    VersionElement.objects.filter(version=child, uuid=UUID).update(index=4)

    row = delete_element(child, UUID)

    row.refresh_from_db()
    assert row.current is None
    assert row.previous == element
    assert row.kind == ChangeKind.MAJOR
    assert row.origin == child
    assert row.change is None
    assert row.index is None
    assert Prefix.objects.filter(pk=element.pk).exists()


@pytest.mark.django_db
def test_deleting_an_added_element_removes_its_row(released, draft):
    parent = released(1)
    child = draft(parent)
    add_element(child, Prefix, {"name": "new", "uri": OTHER_URI}, index=0, element_uuid="new")

    result = delete_element(child, "new")

    assert result is None
    assert not VersionElement.objects.filter(version=child, uuid="new").exists()


@pytest.mark.django_db
def test_a_deleted_element_is_not_an_element_of_the_draft(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)
    delete_element(child, UUID)

    with pytest.raises(ValueError):
        delete_element(child, UUID)
    with pytest.raises(ValueError):
        reorder(child, UUID, 2)


@pytest.mark.django_db
def test_restoring_a_deleted_element_gives_the_parent_variation_back(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)
    delete_element(child, UUID)

    row = edit_element(child, UUID, {"uri": URI}, index=3)

    assert row.current == element
    assert row.index == 3
    assert row.kind is None
    assert row.origin == parent


@pytest.mark.django_db
def test_restoring_a_deleted_element_needs_an_index(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)
    delete_element(child, UUID)

    with pytest.raises(ValueError):
        edit_element(child, UUID, {"uri": URI})


# Reorder


@pytest.mark.django_db
def test_reorder_changes_only_the_index_of_the_draft_row(released, draft):
    parent, element = _released_with_element(released)
    child = _shared_draft(draft, parent, element)
    edit_element(child, UUID, {"uri": OTHER_URI})
    before = _draft_row(child)
    snapshot = (before.current_id, before.previous_id, before.kind, before.change, before.origin_id)

    reorder(child, UUID, 7)

    after = _draft_row(child)
    assert after.index == 7
    assert (after.current_id, after.previous_id, after.kind, after.change, after.origin_id) == snapshot
    assert VersionElement.objects.get(version=parent, uuid=UUID).index == 0


# Add


@pytest.mark.django_db
def test_add_gives_the_variation_the_uuid_and_rejects_a_taken_one(released, draft):
    parent = released(1)
    child = draft(parent)
    add_element(child, Prefix, {"name": "new", "uri": OTHER_URI}, element_uuid="new")

    with pytest.raises(ValueError):
        add_element(child, Prefix, {"name": "again", "uri": OTHER_URI}, element_uuid="new")


# Orphan cleanup


@pytest.mark.django_db
def test_element_models_are_only_element_tables():
    # Prefix is a table of the old Metadata design, not an element, so the job never reads it.
    assert Prefix not in element_models()


@pytest.mark.django_db
def test_orphan_job_removes_unreferenced_variations_and_keeps_referenced_ones(monkeypatch, released):
    monkeypatch.setattr("vitrina.structure.services.element_models", lambda: [Prefix])
    version = released(1)
    referenced = _prefix("used")
    _row(version, referenced)
    orphan = _prefix("orphan")
    previous_only = _prefix("previous")
    _row(released(2), _prefix("kept-current"), previous=previous_only, uuid="other", kind=ChangeKind.MAJOR)

    removed = remove_orphan_variations()

    assert removed == {"vitrina_structure.Prefix": 1}
    assert not Prefix.objects.filter(pk=orphan.pk).exists()
    assert Prefix.objects.filter(pk=referenced.pk).exists()
    assert Prefix.objects.filter(pk=previous_only.pk).exists()


@pytest.mark.django_db
def test_orphan_job_keeps_variations_that_a_draft_row_holds(monkeypatch, released, draft):
    monkeypatch.setattr("vitrina.structure.services.element_models", lambda: [Prefix])
    parent = released(1)
    child = draft(parent)
    add_element(child, Prefix, {"name": "new", "uri": OTHER_URI}, element_uuid="new")

    assert remove_orphan_variations() == {"vitrina_structure.Prefix": 0}
    assert Prefix.objects.filter(name="new").exists()


@pytest.mark.django_db
def test_the_cron_command_leaves_legacy_prefixes_alone():
    orphan = _prefix("unreferenced")

    call_command("remove_orphan_variations")

    assert Prefix.objects.filter(pk=orphan.pk).exists()
