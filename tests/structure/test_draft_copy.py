"""A new draft shares the parent's elements, copied in one INSERT ... SELECT (spec 6.2, 6.3, 6.8 Phase 0 and 3).

`Prefix` stands in for an element table until tasks 26-35 create the children.
"""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.forms.models import model_to_dict
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.helpers import as_lt
from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import DatasetHeader, Metadata, ModelElement, Prefix, Version, VersionElement
from vitrina.structure.services import create_draft, ensure_dataset_header
from vitrina.users.factories import UserFactory

UUID = "a1b2c3"
OTHER = "d4e5f6"
URI = "http://example.com/a/"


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


def _row(version, element, uuid=UUID, previous=None, origin=None, index=0, kind=None, change=None):
    return VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(Prefix),
        uuid=uuid,
        current_id=element.pk,
        previous_id=previous.pk if previous is not None else None,
        kind=kind,
        change=change,
        origin=origin or version,
        index=index,
    )


def _prefix(name: str = "a", uri: str = URI) -> Prefix:
    return Prefix.objects.create(name=name, uri=uri)


def _draft_rows(draft: Version) -> list[VersionElement]:
    return list(VersionElement.objects.filter(version=draft).order_by("index", "pk"))


def _rendered(version: Version) -> list[tuple]:
    """The elements of `version` as a reader sees them: uuid, index and content, in index order."""
    rows = VersionElement.objects.filter(version=version, current_id__isnull=False).order_by("index", "pk")
    return [(row.uuid, row.index, model_to_dict(row.current, exclude=["id"])) for row in rows]


def _insert_count(captured, table: str) -> int:
    return sum(1 for query in captured if query["sql"].startswith(f'INSERT INTO "{table}"'))


@pytest.mark.django_db
def test_only_rows_with_current_are_copied(dataset, released):
    parent = released(1)
    kept = _prefix("kept")
    gone = _prefix("gone")
    _row(parent, kept, uuid="kept", index=0)
    _row(parent, gone, uuid="gone", index=1)
    # A deleted element: `current` is null, `previous` keeps the variation.
    VersionElement.objects.create(
        version=parent,
        element_type=ContentType.objects.get_for_model(Prefix),
        uuid="deleted",
        current_id=None,
        previous_id=gone.pk,
        kind=ChangeKind.MAJOR,
        origin=parent,
        index=None,
    )

    draft = create_draft(dataset, parent=parent)

    assert sorted(row.uuid for row in _draft_rows(draft)) == ["gone", "kept"]
    assert not VersionElement.objects.filter(version=draft, uuid="deleted").exists()


@pytest.mark.django_db
def test_copied_row_shares_the_parent_variation(dataset, released):
    parent = released(1)
    element = _prefix()
    _row(parent, element, index=3)

    draft = create_draft(dataset, parent=parent)

    [row] = _draft_rows(draft)
    assert row.current_id == element.pk
    assert row.previous_id == element.pk
    assert row.current == element
    assert row.previous == element
    assert Prefix.objects.count() == 1


@pytest.mark.django_db
def test_origin_and_index_are_copied_and_kind_and_change_start_null(dataset, released):
    grandparent = released(1)
    parent = released(1, 1, 0)
    element = _prefix()
    _row(parent, element, origin=grandparent, index=7, kind=ChangeKind.PATCH, change={"uri": {"old": "x", "new": URI}})

    draft = create_draft(dataset, parent=parent)

    [row] = _draft_rows(draft)
    assert row.origin == grandparent
    assert row.index == 7
    assert row.kind is None
    assert row.change is None
    assert row.version == draft
    # The parent's row is not changed.
    parent_row = VersionElement.objects.get(version=parent, uuid=UUID)
    assert parent_row.kind == ChangeKind.PATCH
    assert parent_row.change == {"uri": {"old": "x", "new": URI}}


@pytest.mark.django_db
def test_copy_is_one_insert_and_its_query_count_does_not_grow_with_elements(dataset, released):
    small_dataset, large_dataset = DatasetFactory(), DatasetFactory()
    small = VersionFactory(dataset=small_dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1)
    large = VersionFactory(dataset=large_dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1)
    _row(small, _prefix("s0"), uuid="s0")
    for number in range(30):
        _row(large, _prefix(f"l{number}", uri=f"{URI}{number}"), uuid=f"l{number}", index=number)

    with CaptureQueriesContext(connection) as small_queries:
        create_draft(small_dataset, parent=small)
    with CaptureQueriesContext(connection) as large_queries:
        draft = create_draft(large_dataset, parent=large)

    assert _insert_count(large_queries.captured_queries, "version_element") == 1
    assert len(_draft_rows(draft)) == 30
    assert len(large_queries.captured_queries) == len(small_queries.captured_queries)


@pytest.mark.django_db
def test_rendering_from_shared_rows_equals_rendering_from_copied_rows(dataset, released):
    parent = released(1)
    _row(parent, _prefix("a", uri=URI), uuid="a", index=0)
    _row(parent, _prefix("b", uri=OTHER), uuid="b", index=1)
    draft = create_draft(dataset, parent=parent)
    shared = _rendered(draft)

    # The same draft, with each row on its own variation of the same content.
    for row in _draft_rows(draft):
        copy = Prefix.objects.get(pk=row.current_id)
        copy.pk = None
        copy.save()
        row.current_id = copy.pk
        row.save(update_fields=["current_id"])

    assert _rendered(draft) == shared
    assert _rendered(draft) == _rendered(parent)
    assert Prefix.objects.count() == 4


def _model_row(version: Version, name: str) -> VersionElement:
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(ModelElement), current_id__isnull=False
    )
    return next(row for row in rows if row.current.name == name)


@pytest.mark.django_db
def test_a_draft_the_ui_creates_from_a_released_version_has_its_root_rows(app: DjangoTestApp):
    """A model added with no draft open creates the draft: it shares the header and the models of the released version."""
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-draft-root")
    dataset = _dataset(slug)
    released = _import(dataset, _csv(slug, rows=_model("Person", title="Asmuo")))
    Version.objects.filter(pk=released.pk).update(draft=False, major=1, minor=0, patch=0)
    released.refresh_from_db()

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "Company"
    form.submit()

    draft = Version.objects.get(dataset=dataset, draft=True)
    header = VersionElement.objects.get(
        version=released, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    )
    assert VersionElement.objects.get(version=draft, uuid=header.uuid).current_id == header.current_id
    person = _model_row(released, f"{slug}/Person")
    assert VersionElement.objects.get(version=draft, uuid=person.uuid).current_id == person.current_id
    company = _model_row(draft, f"{slug}/Company")
    assert (company.previous_id, company.kind, company.origin_id) == (None, ChangeKind.MINOR, draft.pk)


def _header_rows(version: Version) -> list[VersionElement]:
    return list(
        VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
        )
    )


@pytest.mark.django_db
def test_a_ui_draft_with_no_released_version_gets_its_header_from_the_catalogue(app: DjangoTestApp):
    """Guard for D-043: the first UI model of a dataset with no version gives its root draft a header (spec 6.9).

    The root draft exists before the first model, as the dataset create view makes it, and it has no header row.
    """
    app.set_user(UserFactory(is_staff=True))
    dataset = _dataset(_name("ui-root-header"))

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "Company"
    form.submit()

    draft = Version.objects.get(dataset=dataset, draft=True)
    [header] = _header_rows(draft)
    element = header.current
    assert element.name == Dataset.objects.get(pk=dataset.pk).name
    assert (element.uri, element.type, element.status, element.access, element.visibility, element.eli) == (
        "",
        "",
        "",
        "",
        "",
        "",
    )
    assert element.level is None
    assert header.index is not None
    assert (header.previous_id, header.kind, header.origin_id) == (None, ChangeKind.MINOR, draft.pk)
    assert as_lt(render_manifest(draft))  # the manifest needs the header; it no longer fails


@pytest.mark.django_db
def test_a_second_ui_create_in_the_root_draft_adds_no_second_header(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = _dataset(_name("ui-root-header-twice"))
    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "Company"
    form.submit()
    draft = Version.objects.get(dataset=dataset, draft=True)

    form = app.get(reverse("model-create", args=[dataset.pk, draft.pk])).forms["model-form"]
    form["name"] = "Client"
    form.submit()

    assert len(_header_rows(draft)) == 1


@pytest.mark.django_db
def test_a_copied_draft_keeps_the_header_it_copied(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("ui-copied-header")
    dataset = _dataset(slug)
    released = _import(dataset, _csv(slug, rows=_model("Person", title="Asmuo")))
    Version.objects.filter(pk=released.pk).update(draft=False, major=1, minor=0, patch=0)

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "Company"
    form.submit()

    draft = Version.objects.get(dataset=dataset, draft=True)
    [header] = _header_rows(draft)
    [released_header] = _header_rows(released)
    assert header.uuid == released_header.uuid


@pytest.mark.django_db
def test_ensure_dataset_header_restores_the_deleted_header_row_with_its_own_uuid():
    """A deleted header row is restored with its own uuid, whatever the dataset's `Metadata` rows say (D-017)."""
    dataset = _dataset(_name("header-uuid-restore"))
    draft = create_draft(dataset)
    ensure_dataset_header(draft)
    [header_row] = _header_rows(draft)
    Metadata.objects.filter(metadata_version=draft).update(uuid="not-the-header")
    # A deleted header row keeps its previous element (spec 6.3): the row is deleted, not removed.
    VersionElement.objects.filter(pk=header_row.pk).update(previous_id=header_row.current_id, current_id=None)

    ensure_dataset_header(draft)

    [row] = _header_rows(draft)
    assert row.uuid == header_row.uuid


@pytest.mark.django_db
def test_ensure_dataset_header_gives_a_new_uuid_when_the_draft_has_no_header_row():
    """A draft with no header row gets a new uuid, not the uuid of its `Metadata` row (D-017, D-043)."""
    dataset = _dataset(_name("header-uuid-new"))
    draft = create_draft(dataset)
    meta = Metadata.objects.get(
        content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk, metadata_version=draft
    )

    ensure_dataset_header(draft)

    [header] = _header_rows(draft)
    assert header.uuid != meta.uuid
