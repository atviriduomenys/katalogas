"""The shared read helper of the structure pages: element row, child and implied values (spec 5.9, 6.2; task 35-1-2).

No test here creates a `Metadata` row. The reads must find the values in the element rows alone.
"""

import pytest
from django.contrib.contenttypes.models import ContentType

from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import (
    DatasetHeader,
    DistributionElement,
    EnumElement,
    EnumItemElement,
    Metadata,
    ModelElement,
    ModelScopeElement,
    ParamElement,
    PropertyElement,
    VersionElement,
)
from vitrina.structure.element_reads import (
    access_level,
    distribution_element,
    element_child,
    element_of,
    enum_element,
    enum_item_element,
    implied_of,
    model_element,
    param_element,
    property_element,
    scope_element,
    visibility_level,
)
from vitrina.structure.services import enum_uuid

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


# The key lookups (task 35-1-02b). Each reads the element rows and `VersionElement` only: no `Metadata` row exists here.

HEADER_UUID = "h-1"
MODEL_UUID = "m-1"
OTHER_MODEL_UUID = "m-2"


def _add(version, element, uuid, *, deleted=False):
    """The `VersionElement` of `version` for a saved child row, with its name copies; a deleted one keeps only `previous`."""
    element_type = ContentType.objects.get_for_model(type(element))
    return VersionElement.objects.create(
        version=version,
        element_type=element_type,
        uuid=uuid,
        current_id=None if deleted else element.pk,
        previous_id=element.pk if deleted else None,
        origin=version,
        name=element.name,
        parent_uuid=element.model_uuid if isinstance(element, ModelScopeElement) else "",
    )


def _header(version):
    header = DatasetHeader.objects.create(uuid=HEADER_UUID, name="ds")
    _add(version, header, HEADER_UUID)


@pytest.mark.django_db
def test_model_element_finds_the_model_by_its_short_name(version):
    model = ModelElement.objects.create(uuid=MODEL_UUID, name="ds/Person")
    _add(version, model, MODEL_UUID)
    assert model_element(version, "Person") == model
    assert model_element(version, "ds/Person") == model
    assert not Metadata.objects.filter(uuid=MODEL_UUID).exists()


@pytest.mark.django_db
def test_model_element_is_none_for_a_deleted_or_unknown_model(version):
    _add(version, ModelElement.objects.create(uuid=MODEL_UUID, name="ds/Person"), MODEL_UUID, deleted=True)
    assert model_element(version, "Person") is None
    assert model_element(version, "Other") is None
    assert model_element(version, "") is None


@pytest.mark.django_db
def test_model_element_is_none_in_another_version(version):
    model = ModelElement.objects.create(uuid=MODEL_UUID, name="ds/Person")
    _add(version, model, MODEL_UUID)
    other = VersionFactory(dataset=version.dataset, draft=False, status=VersionStatus.STABLE)
    assert model_element(other, "Person") is None


@pytest.mark.django_db
def test_property_element_finds_the_property_of_the_given_model(version):
    _add(version, ModelElement.objects.create(uuid=MODEL_UUID, name="ds/Person"), MODEL_UUID)
    _add(version, ModelElement.objects.create(uuid=OTHER_MODEL_UUID, name="ds/Place"), OTHER_MODEL_UUID)
    own = PropertyElement.objects.create(uuid="p-1", name="id", model_uuid=MODEL_UUID)
    other = PropertyElement.objects.create(uuid="p-2", name="id", model_uuid=OTHER_MODEL_UUID)
    _add(version, own, "p-1")
    _add(version, other, "p-2")
    assert property_element(version, MODEL_UUID, "id") == own
    assert property_element(version, OTHER_MODEL_UUID, "id") == other
    assert property_element(version, MODEL_UUID, "missing") is None


@pytest.mark.django_db
def test_property_element_is_none_when_deleted(version):
    prop = PropertyElement.objects.create(uuid="p-1", name="id", model_uuid=MODEL_UUID)
    _add(version, prop, "p-1", deleted=True)
    assert property_element(version, MODEL_UUID, "id") is None


@pytest.mark.django_db
def test_enum_element_is_the_named_list_of_the_dataset_header(version):
    _header(version)
    list_uuid = enum_uuid(HEADER_UUID, "Lists")
    enum = EnumElement.objects.create(uuid=list_uuid, name="Lists", owner_uuid=HEADER_UUID)
    _add(version, enum, list_uuid)
    assert enum_element(version, "Lists") == enum
    assert enum_element(version, "Other") is None


@pytest.mark.django_db
def test_enum_element_is_none_when_deleted_or_without_a_header(version):
    assert enum_element(version, "Lists") is None
    _header(version)
    enum = EnumElement.objects.create(uuid=enum_uuid(HEADER_UUID, "Lists"), name="Lists", owner_uuid=HEADER_UUID)
    _add(version, enum, enum.uuid, deleted=True)
    assert enum_element(version, "Lists") is None


@pytest.mark.django_db
def test_enum_item_element_needs_the_item_of_the_given_list(version):
    item = EnumItemElement.objects.create(uuid="i-1", enum_uuid="l-1", prepare="a")
    _add(version, item, "i-1")
    assert enum_item_element(version, "l-1", "i-1") == item
    assert enum_item_element(version, "l-2", "i-1") is None
    assert enum_item_element(version, "l-1", "unknown") is None


@pytest.mark.django_db
def test_enum_item_element_is_none_when_deleted(version):
    item = EnumItemElement.objects.create(uuid="i-1", enum_uuid="l-1", prepare="a")
    _add(version, item, "i-1", deleted=True)
    assert enum_item_element(version, "l-1", "i-1") is None


@pytest.mark.django_db
def test_scope_element_finds_the_scope_of_the_given_model_by_name(version):
    scope = ModelScopeElement.objects.create(uuid="s-1", name="main", model_uuid=MODEL_UUID)
    _add(version, scope, "s-1")
    assert scope_element(version, MODEL_UUID, "main") == scope
    assert scope_element(version, OTHER_MODEL_UUID, "main") is None
    assert scope_element(version, MODEL_UUID, "other") is None


@pytest.mark.django_db
def test_scope_element_is_none_when_deleted(version):
    scope = ModelScopeElement.objects.create(uuid="s-1", name="main", model_uuid=MODEL_UUID)
    _add(version, scope, "s-1", deleted=True)
    assert scope_element(version, MODEL_UUID, "main") is None


@pytest.mark.django_db
def test_param_element_finds_the_param_of_the_owner_by_name(version):
    param = ParamElement.objects.create(uuid="pa-1", name="year", owner_uuid="r-1")
    _add(version, param, "pa-1")
    assert param_element(version, "r-1", "year") == param
    assert param_element(version, "r-2", "year") is None
    assert param_element(version, "r-1", "other") is None


@pytest.mark.django_db
def test_param_element_is_none_when_deleted(version):
    param = ParamElement.objects.create(uuid="pa-1", name="year", owner_uuid="r-1")
    _add(version, param, "pa-1", deleted=True)
    assert param_element(version, "r-1", "year") is None


@pytest.mark.django_db
def test_distribution_element_finds_the_resource_by_name(version):
    dist = DistributionElement.objects.create(uuid="d-1", name="data.csv")
    _add(version, dist, "d-1")
    assert distribution_element(version, "data.csv") == dist
    assert distribution_element(version, "other.csv") is None
    assert not Metadata.objects.filter(uuid="d-1").exists()


@pytest.mark.django_db
def test_distribution_element_is_none_when_deleted_or_in_another_version(version):
    dist = DistributionElement.objects.create(uuid="d-1", name="data.csv")
    _add(version, dist, "d-1", deleted=True)
    other = VersionFactory(dataset=version.dataset, draft=False, status=VersionStatus.STABLE)
    assert distribution_element(version, "data.csv") is None
    assert distribution_element(other, "data.csv") is None
