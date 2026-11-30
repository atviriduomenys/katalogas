"""The shared read helper of the structure pages: element row, child and implied values (spec 5.9, 6.2; task 35-1-2).

No test here creates a `Metadata` row. The reads must find the values in the element rows alone.
"""

import pytest
from django.contrib.contenttypes.models import ContentType

from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Metadata, ModelElement, PropertyElement, VersionElement
from vitrina.structure.element_reads import (
    access_level,
    element_child,
    element_of,
    implied_of,
    visibility_level,
)

UUID = "m-1"


@pytest.fixture
def version():
    return VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)


def _model_row(version, uuid=UUID, name="Model", implied=None, current=True):
    element = ModelElement.objects.create(uuid=uuid, name=name, access="public")
    row = VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(ModelElement),
        uuid=uuid,
        current_id=element.pk if current else None,
        origin=version,
        implied=implied,
    )
    return row, element


@pytest.mark.django_db
def test_element_of_returns_the_current_row_of_the_version(version):
    row, _ = _model_row(version)
    assert element_of(version, UUID) == row


@pytest.mark.django_db
def test_element_of_is_none_for_a_deleted_or_unknown_element(version):
    _model_row(version, current=False)
    assert element_of(version, UUID) is None
    assert element_of(version, "unknown") is None


@pytest.mark.django_db
def test_element_child_returns_the_child_of_the_given_model(version):
    _, element = _model_row(version)
    assert element_child(version, ModelElement, UUID) == element


@pytest.mark.django_db
def test_element_child_is_none_for_another_element_type(version):
    _model_row(version)
    assert element_child(version, PropertyElement, UUID) is None


@pytest.mark.django_db
def test_implied_of_returns_the_implied_values_of_the_row(version):
    _model_row(version, implied={"level": 3, "average_level": 2})
    assert implied_of(version, UUID) == {"level": 3, "average_level": 2}


@pytest.mark.django_db
def test_implied_of_is_empty_when_there_are_none(version):
    _model_row(version, implied=None)
    assert implied_of(version, UUID) == {}
    assert implied_of(version, "unknown") == {}


@pytest.mark.django_db
def test_reads_do_not_need_a_metadata_row(version):
    _model_row(version, implied={"level": 1})
    assert not Metadata.objects.filter(uuid=UUID).exists()
    assert element_child(version, ModelElement, UUID).access == "public"
    assert implied_of(version, UUID) == {"level": 1}


@pytest.mark.parametrize(
    "value, expected",
    [
        ("private", Metadata.PRIVATE),
        ("protected", Metadata.PROTECTED),
        ("public", Metadata.PUBLIC),
        ("open", Metadata.OPEN),
    ],
)
def test_access_level_maps_the_element_value_to_the_metadata_scale(value, expected):
    assert access_level(value) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        ("private", Metadata.PRIVATE),
        ("protected", Metadata.PROTECTED),
        ("package", Metadata.PACKAGE),
        ("public", Metadata.VISIBILITY_PUBLIC),
    ],
)
def test_visibility_level_maps_the_element_value_to_the_metadata_scale(value, expected):
    assert visibility_level(value) == expected


@pytest.mark.parametrize("func", [access_level, visibility_level])
def test_empty_level_is_none(func):
    assert func("") is None
    assert func(None) is None
