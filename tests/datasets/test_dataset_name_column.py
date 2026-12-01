"""The catalogue name is the `Dataset.name` column (D-064, spec 6.9).

Until 35-1-15 every writer sets the column and the dataset's first `Metadata` row name to the same value.
"""

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp
from rest_framework import status

from tests.structure.test_dataset_header import _csv, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.api.factories import APIKeyFactory
from vitrina.classifiers.factories import ConceptFactory
from vitrina.classifiers.models import ConceptSchema
from vitrina.datasets.factories import (
    DatasetAttributionFactory,
    DatasetFactory,
    DCATResourceSubclassFactory,
    FrequencyFactory,
)
from vitrina.datasets.models import Attribution, Dataset, DCATResourceSubclass
from vitrina.orgs.factories import OrganizationFactory, RepresentativeFactory
from vitrina.structure.factories import MetadataFactory
from vitrina.structure.models import Metadata, Model
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db
BACKFILL = "vitrina.datasets.migrations.0049_dataset_name_column"


def _column(dataset: Dataset) -> str:
    return Dataset.objects.values_list("name", flat=True).get(pk=dataset.pk)


def _first_metadata_name(dataset: Dataset) -> str:
    rows = Metadata.objects.filter(content_type=ContentType.objects.get_for_model(Dataset), object_id=dataset.pk)
    return rows.order_by("pk").values_list("name", flat=True).first()


def _assert_column_is_first_metadata_name(dataset: Dataset, expected: str) -> None:
    assert _column(dataset) == _first_metadata_name(dataset) == expected


def test_import_leaves_the_column_equal_to_the_first_metadata_name():
    name = _name("columnimport")
    dataset = _dataset(name)

    _import(dataset, _csv(name))

    _assert_column_is_first_metadata_name(dataset, name)


def test_catalogue_edit_sets_the_column_and_the_first_metadata_name(app: DjangoTestApp):
    org = OrganizationFactory()
    dataset = DatasetFactory(organization=org)
    app.set_user(UserFactory(is_staff=True))

    form = app.get(reverse("dataset-change", kwargs={"pk": dataset.id})).forms["dataset-form"]
    form["title"] = "Edited title"
    form["name"] = f"{org.name}columnedit"
    form.submit()

    _assert_column_is_first_metadata_name(dataset, f"{org.name}columnedit")


def test_ui_create_sets_the_column_and_the_first_metadata_name(app: DjangoTestApp):
    FrequencyFactory(is_default=True)
    subclass = DCATResourceSubclassFactory()
    org = OrganizationFactory(name="data/gov/org")
    app.set_user(UserFactory(is_staff=True))
    form = app.get(reverse("dataset-add", kwargs={"pk": org.id, "subclass_uuid": subclass.pk})).forms["dataset-form"]
    form["title"] = "Column UI title"
    form["description"] = "Column UI description"
    form["access_rights"] = Dataset.PUBLIC
    form["name"] = "data/gov/org/columnui"
    form.submit()

    dataset = Dataset.objects.filter(translations__title="Column UI title").distinct().get()
    _assert_column_is_first_metadata_name(dataset, "data/gov/org/columnui")


def test_api_create_sets_the_column_and_the_first_metadata_name(app: DjangoTestApp):
    organization = OrganizationFactory()
    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
    )
    APIKeyFactory(representative=representative)
    app.extra_environ.update({"HTTP_AUTHORIZATION": "ApiKey test"})

    response = app.post(reverse("api-dataset"), {"title": "Column API", "description": "Column API"})

    assert response.status_code == status.HTTP_200_OK
    dataset = Dataset.objects.filter(translations__title="Column API").distinct().get()
    assert _first_metadata_name(dataset)
    assert _column(dataset) == _first_metadata_name(dataset) != ""


def test_dcat_create_sets_the_column_and_the_first_metadata_name(app: DjangoTestApp):
    org = OrganizationFactory()
    subclass = DCATResourceSubclassFactory(name=DCATResourceSubclass.DATASET)
    frequency = FrequencyFactory()
    app.set_user(UserFactory(is_staff=True))

    url = reverse("dcat-dataset-create", kwargs={"organization_id": org.pk, "subclass_uuid": subclass.pk})
    form = app.get(url).forms["wizard-fragment-form"]
    form["title"] = "Column DCAT"
    form["description"] = "Column DCAT description"
    form["name"] = "columndcat"
    form["organization"].force_value(str(org.pk))
    form["frequency"] = frequency.pk
    form["version_notes"] = "v1"
    form.submit()

    dataset = Dataset.objects.filter(translations__title="Column DCAT").distinct().get()
    _assert_column_is_first_metadata_name(dataset, f"{org.name}columndcat")


def test_dcat_edit_sets_the_column_and_the_first_metadata_name(app: DjangoTestApp):
    org = OrganizationFactory()
    subclass = DCATResourceSubclassFactory(name=DCATResourceSubclass.INFORMATION_SYSTEM)
    importance = ConceptFactory(
        concept_schemas=[ConceptSchema.objects.get(uri=Dataset.INFORMATION_SYSTEM_IMPORTANCE_SCHEMA_URI)]
    )
    is_type = ConceptFactory(
        concept_schemas=[ConceptSchema.objects.get(uri=Dataset.INFORMATION_SYSTEM_TYPE_SCHEMA_URI)]
    )
    dataset = DatasetFactory(
        organization=org,
        subclass=subclass,
        is_public=False,
        information_system_importance=importance,
        information_system_type=is_type,
        information_system_publishers=[org],
    )
    DatasetAttributionFactory(
        dataset=dataset,
        attribution=Attribution.objects.get(name=Attribution.CREATOR),
        organization=org,
    )
    app.set_user(UserFactory(is_staff=True))

    url = reverse("dcat-dataset-update", kwargs={"organization_id": org.pk, "dataset_id": dataset.pk})
    form = app.get(url).forms["wizard-fragment-form"]
    form["title"] = "New Title"
    form["description"] = "New description"
    form["name"] = "columnedit"
    form["identifier"] = "1234"
    form["information_system_importance"] = importance.pk
    form["information_system_type"] = is_type.pk
    form["information_system_publishers"] = [str(org.pk)]
    form["creator"].force_value(str(org.pk))
    form["information_system_assessment_url"] = "https://example.com/assessment"
    form.submit()

    _assert_column_is_first_metadata_name(dataset, f"{org.name}columnedit")


def test_backfill_copies_the_first_metadata_name_of_each_dataset():
    named = DatasetFactory(metadata="backfill/first")
    MetadataFactory(
        dataset=named,
        content_type=ContentType.objects.get_for_model(Dataset),
        object_id=named.pk,
        name="backfill/second",
    )
    model_row = MetadataFactory(
        dataset=named,
        content_type=ContentType.objects.get_for_model(Model),
        object_id=named.pk,
        name="backfill/model",
    )
    other = DatasetFactory(metadata="backfill/other")
    expected = {named.pk: _first_metadata_name(named), other.pk: _first_metadata_name(other)}
    Dataset.objects.filter(pk__in=expected).update(name="")

    importlib.import_module(BACKFILL).fill_dataset_name(django_apps, None)

    assert expected == {named.pk: "backfill/first", other.pk: "backfill/other"}
    assert Dataset.objects.filter(pk=named.pk).values_list("name", flat=True).get() == "backfill/first"
    assert Dataset.objects.filter(pk=other.pk).values_list("name", flat=True).get() == "backfill/other"
    assert model_row.name == "backfill/model"


def test_backfill_gives_an_empty_name_to_a_dataset_with_no_metadata_row():
    dataset = DatasetFactory(metadata="backfill/none")
    Metadata.objects.filter(content_type=ContentType.objects.get_for_model(Dataset), object_id=dataset.pk).delete()
    Dataset.objects.filter(pk=dataset.pk).update(name="stale")

    importlib.import_module(BACKFILL).fill_dataset_name(django_apps, None)

    assert _column(dataset) == ""
