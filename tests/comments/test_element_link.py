"""The element link of a structure comment: the backfill of the migration and the write of the import (spec 6.2, 6.8
Phase 3, D-052; task 35-1-13 subtask 02)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType

from tests.structure.helpers import legacy_metadata_row
from tests.structure.test_element_rows import add_element
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.test_dataset_header import _csv, _name
from tests.structure.test_structure_comment import (
    PERSON,
    PERSON_ID,
    _comment,
    _released,
    _rows,
    _with_comments,
)
from vitrina.comments.models import Comment
from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import VersionStatus
from vitrina.structure.factories import BaseFactory, ModelFactory, VersionFactory
from vitrina.structure.models import Base, BaseElement, Model, StructureComment, VersionElement
from vitrina.structure.services import comment_uuid, create_draft
from vitrina.templatetags import comment_tags
from vitrina.users.factories import UserFactory

backfill = importlib.import_module("vitrina.comments.migrations.0006_comment_element_link")
base_backfill = importlib.import_module("vitrina.comments.migrations.0007_comment_base_element_link")


LINKED_UUID = "5c1e0a8e-5555-4a6b-8f7a-000000000001"
UNMATCHED_UUID = "5c1e0a8e-5555-4a6b-8f7a-000000000002"
MODEL_UUID = "5c1e0a8e-5555-4a6b-8f7a-000000000003"


def _structure_comment(version, uuid_: str) -> VersionElement:
    element = StructureComment.objects.create(uuid=uuid_, uri="http://example.com/c", prepare="")
    return add_element(version, element, uuid_)


def _legacy_comment(dataset, version, uuid_: str) -> Comment:
    """A `STRUCTURE` comment with its `Metadata` row in `version`, as the import wrote it before the link."""
    comment = Comment.objects.create(
        user=UserFactory(),
        type=Comment.STRUCTURE,
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        body="",
    )
    legacy_metadata_row(
        dataset=dataset,
        uuid=uuid_,
        content_type=ContentType.objects.get_for_model(Comment),
        object_id=comment.pk,
        metadata_version=version,
    )
    return comment


@pytest.mark.django_db
def test_backfill_links_a_structure_comment_to_the_element_row_of_its_version():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    row = _structure_comment(version, LINKED_UUID)
    comment = _legacy_comment(dataset, version, LINKED_UUID)

    backfill.backfill_element_link(django_apps, None)

    comment.refresh_from_db()
    assert comment.element_type == ContentType.objects.get_for_model(VersionElement)
    assert comment.element_id == row.pk


@pytest.mark.django_db
def test_backfill_leaves_a_comment_with_no_matching_element_row_unlinked():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    _structure_comment(version, LINKED_UUID)
    comment = _legacy_comment(dataset, version, UNMATCHED_UUID)

    backfill.backfill_element_link(django_apps, None)

    comment.refresh_from_db()
    assert comment.element_type is None
    assert comment.element_id is None
    assert Comment.objects.filter(pk=comment.pk).exists()


@pytest.mark.django_db
def test_each_version_page_lists_only_its_own_structure_comment():
    name = _name("comment-page")
    dataset = _dataset(name)
    csv = _csv(name, rows=_with_comments(PERSON, _comment(ref="note"), id=PERSON_ID))
    version = _released(_import(dataset, csv))
    second = create_draft(dataset, version)
    _import(dataset, csv, second)

    for draft in (version, second):
        [model] = Model.objects.filter(metadata_version=draft)
        [comment] = Comment.objects.filter(element_id=_rows(draft).get().pk)
        page = comment_tags.comments({"request": None}, model, AnonymousUser(), True)["comments"]
        assert [listed for listed, _form, _child in page] == [comment]


@pytest.mark.django_db
def test_backfill_links_a_structure_comment_by_its_parent_model_uuid_and_position():
    """The 0051 rule: a comment with a random `Metadata.uuid` is the element `comment_uuid(model uuid, order)`."""
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    model = ModelFactory(metadata_version=version, dataset=dataset)
    legacy_metadata_row(
        dataset=dataset,
        uuid=MODEL_UUID,
        content_type=ContentType.objects.get_for_model(Model),
        object_id=model.pk,
        metadata_version=version,
    )
    comment = Comment.objects.create(
        user=UserFactory(),
        type=Comment.STRUCTURE,
        content_type=ContentType.objects.get_for_model(Model),
        object_id=model.pk,
        body="",
    )
    legacy_metadata_row(
        dataset=dataset,
        content_type=ContentType.objects.get_for_model(Comment),
        object_id=comment.pk,
        metadata_version=version,
        order=1,
    )
    row = _structure_comment(version, comment_uuid(MODEL_UUID, 1))

    backfill.backfill_element_link(django_apps, None)

    comment.refresh_from_db()
    assert comment.element_type == ContentType.objects.get_for_model(VersionElement)
    assert comment.element_id == row.pk


@pytest.mark.django_db
def test_0006_backfill_links_a_base_comment_to_the_base_row_of_its_version():
    """The state after 0006 (D-054 step 3); 0007 links the comment to its StructureComment row (D-055)."""
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    model = ModelFactory(metadata_version=version, dataset=dataset)
    base = BaseFactory(model=model, metadata_version=version)
    model.base = base
    model.save(update_fields=["base"])
    legacy_metadata_row(
        dataset=dataset,
        uuid=MODEL_UUID,
        content_type=ContentType.objects.get_for_model(Model),
        object_id=model.pk,
        metadata_version=version,
    )
    row = add_element(version, BaseElement.objects.create(uuid="b-1", name="Person", model_uuid=MODEL_UUID), "b-1")
    comment = Comment.objects.create(
        user=UserFactory(),
        type=Comment.STRUCTURE,
        content_type=ContentType.objects.get_for_model(Base),
        object_id=base.pk,
        body="",
    )
    legacy_metadata_row(
        dataset=dataset,
        content_type=ContentType.objects.get_for_model(Comment),
        object_id=comment.pk,
        metadata_version=version,
        order=1,
    )

    backfill.backfill_element_link(django_apps, None)

    comment.refresh_from_db()
    assert comment.element_type == ContentType.objects.get_for_model(VersionElement)
    assert comment.element_id == row.pk


def _legacy_base(dataset, version) -> Base:
    """A model of `version` with its legacy base and the model's `Metadata` row (uuid MODEL_UUID)."""
    model = ModelFactory(metadata_version=version, dataset=dataset)
    base = BaseFactory(model=model, metadata_version=version)
    model.base = base
    model.save(update_fields=["base"])
    legacy_metadata_row(
        dataset=dataset,
        uuid=MODEL_UUID,
        content_type=ContentType.objects.get_for_model(Model),
        object_id=model.pk,
        metadata_version=version,
    )
    return base


def _base_comment(dataset, version, base: Base) -> Comment:
    """A `STRUCTURE` comment of the legacy base, with its `Metadata` row in `version` (order 1)."""
    comment = Comment.objects.create(
        user=UserFactory(),
        type=Comment.STRUCTURE,
        content_type=ContentType.objects.get_for_model(Base),
        object_id=base.pk,
        body="",
    )
    legacy_metadata_row(
        dataset=dataset,
        content_type=ContentType.objects.get_for_model(Comment),
        object_id=comment.pk,
        metadata_version=version,
        order=1,
    )
    return comment


@pytest.mark.django_db
def test_backfill_links_a_base_comment_to_the_structure_comment_of_its_base_row():
    """D-055: the link is the `StructureComment` row `comment_uuid(base row uuid, rank)`, not the base row."""
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    base = _legacy_base(dataset, version)
    add_element(version, BaseElement.objects.create(uuid="b-1", name="Person", model_uuid=MODEL_UUID), "b-1")
    row = add_element(
        version,
        StructureComment.objects.create(uuid=comment_uuid("b-1", 1), uri="u", prepare="p"),
        comment_uuid("b-1", 1),
    )
    comment = _base_comment(dataset, version, base)

    base_backfill.backfill_base_element_link(django_apps, None)

    comment.refresh_from_db()
    assert comment.element_type == ContentType.objects.get_for_model(VersionElement)
    assert comment.element_id == row.pk
    assert (comment.prepare, comment.uri) == ("p", "u")


@pytest.mark.django_db
def test_backfill_links_a_base_comment_to_the_second_base_row_when_the_first_has_no_structure_row():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    base = _legacy_base(dataset, version)
    add_element(version, BaseElement.objects.create(uuid="b-1", name="Person", model_uuid=MODEL_UUID), "b-1")
    add_element(version, BaseElement.objects.create(uuid="b-2", name="Person", model_uuid=MODEL_UUID), "b-2")
    row = add_element(
        version,
        StructureComment.objects.create(uuid=comment_uuid("b-2", 1), uri="u", prepare="p"),
        comment_uuid("b-2", 1),
    )
    comment = _base_comment(dataset, version, base)

    base_backfill.backfill_base_element_link(django_apps, None)

    comment.refresh_from_db()
    assert comment.element_id == row.pk
    assert (comment.prepare, comment.uri) == ("p", "u")
