"""The author name of a model or property comment is shown through its element row (task 35-1-13 unit 08, D-061)."""

import pytest
from django.contrib.contenttypes.models import ContentType
from uuid import uuid4

from tests.structure.helpers import add_element_row, add_model_element
from vitrina.comments.factories import CommentFactory
from vitrina.comments.models import Comment
from vitrina.datasets.factories import DatasetFactory
from vitrina.orgs.factories import OrganizationFactory, RepresentativeFactory
from vitrina.orgs.models import Organization, Representative
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Model, Property, PropertyElement, StructureComment, VersionElement
from vitrina.templatetags.comment_tags import get_author_name
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db

NOT_LEGACY_PK = 987654


@pytest.fixture
def organization():
    return OrganizationFactory(kind=Organization.ORG)


@pytest.fixture
def coordinator(organization):
    user = UserFactory(first_name="Koord", last_name="Inatorius")
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(Organization),
        object_id=organization.pk,
        user=user,
        role=Representative.OPEN_DATA_COORDINATOR,
    )
    return user


@pytest.fixture
def version(organization):
    return VersionFactory(dataset=DatasetFactory(organization=organization), draft=True, status=VersionStatus.DRAFT)


def _author(first="Jonas", last="Jonaitis"):
    return UserFactory(first_name=first, last_name=last)


def test_model_comment_linked_to_its_element_row_shows_the_author_to_a_coordinator(version, coordinator):
    model = add_model_element(version, "test/dataset/Model")
    row = VersionElement.objects.get(version=version, current_id=model.pk)
    comment = CommentFactory(
        type=Comment.STRUCTURE,
        content_type=ContentType.objects.get_for_model(Model),
        object_id=NOT_LEGACY_PK,
        element_type=ContentType.objects.get_for_model(StructureComment),
        element_id=row.pk,
        user=_author(),
    )

    assert get_author_name(comment, coordinator) == "Jonas Jonaitis"


def test_property_comment_linked_to_its_element_row_shows_the_author_to_a_coordinator(version, coordinator):
    model = add_model_element(version, "test/dataset/Model")
    model_uuid = VersionElement.objects.get(version=version, current_id=model.pk).uuid
    prop = PropertyElement.objects.create(uuid=str(uuid4()), name="id", model_uuid=model_uuid)
    row = add_element_row(version, prop, prop.uuid, "id", parent_uuid=model_uuid)
    comment = CommentFactory(
        type=Comment.STRUCTURE,
        content_type=ContentType.objects.get_for_model(Property),
        object_id=NOT_LEGACY_PK,
        element_type=ContentType.objects.get_for_model(StructureComment),
        element_id=row.pk,
        user=_author(),
    )

    assert get_author_name(comment, coordinator) == "Jonas Jonaitis"


def test_form_comment_on_an_element_row_shows_the_author_to_a_coordinator(version, coordinator):
    model = add_model_element(version, "test/dataset/Model")
    row = VersionElement.objects.get(version=version, current_id=model.pk)
    comment = CommentFactory(
        type=Comment.USER,
        content_type=ContentType.objects.get_for_model(VersionElement),
        object_id=row.pk,
        user=_author(),
    )

    assert get_author_name(comment, coordinator) == "Jonas Jonaitis"


def test_reply_under_a_linked_structure_comment_shows_the_author_to_a_coordinator(version, coordinator):
    model = add_model_element(version, "test/dataset/Model")
    row = VersionElement.objects.get(version=version, current_id=model.pk)
    top = CommentFactory(
        type=Comment.STRUCTURE,
        content_type=ContentType.objects.get_for_model(VersionElement),
        object_id=row.pk,
        element_type=ContentType.objects.get_for_model(StructureComment),
        element_id=row.pk,
        user=_author("Pirmas", "Autorius"),
    )
    reply = CommentFactory(
        type=Comment.USER,
        content_type=ContentType.objects.get_for_model(Model),
        object_id=NOT_LEGACY_PK,
        parent=top,
        user=_author("Antras", "Atsakymas"),
    )

    assert get_author_name(reply, coordinator) == "Antras Atsakymas"


def test_comment_with_no_link_shows_no_author_name(coordinator):
    comment = CommentFactory(
        type=Comment.STRUCTURE,
        content_type=ContentType.objects.get_for_model(Model),
        object_id=NOT_LEGACY_PK,
        user=_author(),
    )

    assert get_author_name(comment, coordinator) == "Sistemos naudotojas"
