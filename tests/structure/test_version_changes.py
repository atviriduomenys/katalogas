"""The changes and deletions of a version, for the version page (spec 5.6, 6.2, 6.8 Phase 3).

`Prefix` stands in for an element table, as in test_element_writers.py, until tasks 26-35 create the children. `uri`
is MAJOR and `object_id` is PATCH.
"""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Prefix, Version, VersionElement
from vitrina.structure.services import (
    add_element,
    create_draft,
    delete_element,
    edit_element,
    reorder,
    version_changes,
)

UUID = "a1b2c3"
URI = "http://example.com/a/"
OTHER_URI = "http://example.com/other/"


def _prefix(name: str = "a", uri: str = URI) -> Prefix:
    return Prefix.objects.create(name=name, uri=uri)


@pytest.fixture
def parent():
    """Released 1.0.0 with one element, which it added."""
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(Prefix),
        uuid=UUID,
        current_id=_prefix().pk,
        kind=ChangeKind.MINOR,
        origin=version,
        index=0,
    )
    return version


def _draft(parent: Version) -> Version:
    """A draft on `parent` made the way the app makes it, so its rows share the parent's variations (task 23)."""
    return create_draft(parent.dataset, parent)


@pytest.mark.django_db
def test_an_unchanged_element_is_not_listed(parent):
    draft = _draft(parent)
    reorder(draft, UUID, 3)  # an index change alone has no kind

    changes = version_changes(draft)

    assert changes.changed == []
    assert changes.added == []
    assert changes.deleted == []


@pytest.mark.django_db
def test_a_changed_element_lists_each_changed_field_with_old_and_new(parent):
    draft = _draft(parent)
    edit_element(draft, UUID, {"uri": OTHER_URI, "object_id": 7})

    [item] = version_changes(draft).changed

    assert item.row.kind == ChangeKind.MAJOR
    assert [(change.name, change.old, change.new) for change in item.changes] == [
        ("object_id", None, 7),
        ("uri", URI, OTHER_URI),
    ]
    assert all(change.label for change in item.changes)


@pytest.mark.django_db
def test_a_patch_change_is_listed_with_kind_patch(parent):
    draft = _draft(parent)
    edit_element(draft, UUID, {"object_id": 7})

    [item] = version_changes(draft).changed

    assert item.row.kind == ChangeKind.PATCH
    assert [change.name for change in item.changes] == ["object_id"]


@pytest.mark.django_db
def test_an_added_element_is_listed_as_added(parent):
    draft = _draft(parent)
    add_element(draft, Prefix, {"name": "new", "uri": OTHER_URI}, index=1, element_uuid="new")

    changes = version_changes(draft)

    [item] = changes.added
    assert item.title == "new"
    assert item.row.kind == ChangeKind.MINOR
    assert changes.changed == []
    assert changes.deleted == []


@pytest.mark.django_db
def test_a_deleted_element_is_listed_once_with_its_last_content(parent):
    draft = _draft(parent)
    delete_element(draft, UUID)

    changes = version_changes(draft)

    [item] = changes.deleted
    assert item.title == "a"
    assert {value.name: value.value for value in item.content} == {"name": "a", "uri": URI}
    assert item.row.origin == draft
    assert changes.changed == []
    assert changes.added == []


@pytest.mark.django_db
def test_a_later_version_does_not_list_a_deleted_element(parent):
    draft = _draft(parent)
    delete_element(draft, UUID)
    draft.draft, draft.status, draft.major = False, VersionStatus.PRE_RELEASE, 2
    draft.save()

    later = _draft(draft)

    assert [item.title for item in version_changes(draft).deleted] == ["a"]
    assert version_changes(later).deleted == []
    assert version_changes(later).changed == []


@pytest.mark.django_db
def test_version_page_lists_the_changes_and_the_deletion(app: DjangoTestApp, parent):
    draft = _draft(parent)
    add_element(draft, Prefix, {"name": "new", "uri": OTHER_URI}, index=1, element_uuid="new")
    delete_element(draft, UUID)

    response = app.get(reverse("version-detail", args=[parent.dataset.pk, draft.pk]))

    assert [item.title for item in response.context["changes"].added] == ["new"]
    assert [item.title for item in response.context["changes"].deleted] == ["a"]
    assert "Ištrinta" in response.text
    assert "a" in response.text
