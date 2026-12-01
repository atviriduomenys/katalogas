"""The element link of a structure comment: the backfill of the migration and the write of the import (spec 6.2, 6.8
Phase 3, D-052; task 35-1-13 subtask 02)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from tests.structure.test_element_rows import add_element
from vitrina.comments.models import Comment
from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import VersionStatus
from vitrina.structure.factories import MetadataFactory, VersionFactory
from vitrina.structure.models import StructureComment, VersionElement

backfill = importlib.import_module("vitrina.comments.migrations.0006_comment_element_link")

LINKED_UUID = "5c1e0a8e-5555-4a6b-8f7a-000000000001"
UNMATCHED_UUID = "5c1e0a8e-5555-4a6b-8f7a-000000000002"


def _structure_comment(version, uuid_: str) -> VersionElement:
    element = StructureComment.objects.create(uuid=uuid_, uri="http://example.com/c", prepare="")
    return add_element(version, element, uuid_)


def _legacy_comment(dataset, version, uuid_: str) -> Comment:
    """A `STRUCTURE` comment with its `Metadata` row in `version`, as the import wrote it before the link."""
    comment = Comment.objects.create(
        type=Comment.STRUCTURE,
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        body="",
    )
    MetadataFactory(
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
