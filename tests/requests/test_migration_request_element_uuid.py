"""Backfill of `RequestObject.element_uuid` for model and property requests (D-036)."""

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType

from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.requests.factories import RequestFactory
from vitrina.requests.models import RequestObject
from tests.structure.helpers import legacy_metadata_row
from vitrina.structure.factories import ModelFactory, PropertyFactory
from vitrina.structure.models import Model, Property

migration = importlib.import_module("vitrina.requests.migrations.0011_requestobject_element_uuid")


@pytest.mark.django_db
def test_backfill_sets_the_element_uuid_of_model_and_property_requests_only():
    dataset = DatasetFactory()
    model = ModelFactory(dataset=dataset)
    legacy_metadata_row(
        content_type=ContentType.objects.get_for_model(Model),
        object_id=model.pk,
        dataset=dataset,
        name="datasets/x/Person",
        uuid="m-uuid",
    )
    prop = PropertyFactory(model=model)
    legacy_metadata_row(
        content_type=ContentType.objects.get_for_model(Property),
        object_id=prop.pk,
        dataset=dataset,
        name="id",
        uuid="p-uuid",
    )
    model_request = RequestObject.objects.create(
        request=RequestFactory(), content_type=ContentType.objects.get_for_model(Model), object_id=model.pk
    )
    prop_request = RequestObject.objects.create(
        request=RequestFactory(), content_type=ContentType.objects.get_for_model(Property), object_id=prop.pk
    )
    orphan_request = RequestObject.objects.create(
        request=RequestFactory(), content_type=ContentType.objects.get_for_model(Model), object_id=987654
    )
    dataset_request = RequestObject.objects.create(
        request=RequestFactory(), content_type=ContentType.objects.get_for_model(Dataset), object_id=dataset.pk
    )

    migration.backfill_element_uuid(django_apps, None)

    model_request.refresh_from_db()
    prop_request.refresh_from_db()
    orphan_request.refresh_from_db()
    dataset_request.refresh_from_db()
    assert model_request.element_uuid == "m-uuid"
    assert prop_request.element_uuid == "p-uuid"
    assert orphan_request.element_uuid is None
    assert dataset_request.element_uuid is None
    assert RequestObject.objects.count() == 4
