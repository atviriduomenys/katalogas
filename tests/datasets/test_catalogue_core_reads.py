"""The catalogue core reads the catalogue fields, and the structure names of the current version (spec 6.9, D-030).

Task 35-1-09 unit 01. No test here creates a `Metadata` row or a legacy `Model`: the values come from the element rows
(`ModelElement`, `PropertyElement`, `DatasetHeader`, `VersionElement`) of `Dataset.latest_version()`.
"""

import re
import uuid

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_webtest import DjangoTestApp

from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.form_helpers import validate_dataset_name
from vitrina.datasets.helpers import generate_dataset_name, generate_unique_dataset_name
from vitrina.datasets.models import Dataset, DatasetStructure
from vitrina.sitemaps import ModelSitemap
from vitrina.orgs.factories import OrganizationFactory
from vitrina.resources.factories import DatasetDistributionFactory, UapiFormat
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from tests.structure.helpers import add_element_row, add_model_element
from vitrina.structure.models import DatasetHeader, PropertyElement


def _model(version, uuid_, name, title="", description=""):
    return add_model_element(version, name, uuid_, title=title, description=description)


def _property(version, uuid_, model_uuid, name, title="", description=""):
    element = PropertyElement.objects.create(
        uuid=uuid_, name=name, model_uuid=model_uuid, title=title, description=description
    )
    add_element_row(version, element, uuid_, name, parent_uuid=model_uuid)
    return element


def _header(version, name):
    header = DatasetHeader.objects.create(uuid=str(uuid.uuid4()), name=name)
    add_element_row(version, header, header.uuid, name)
    return header


def _draft(dataset, **kwargs):
    return VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT, **kwargs)


def _released(dataset, major, minor=0, patch=0):
    return VersionFactory(
        dataset=dataset,
        draft=False,
        status=VersionStatus.STABLE,
        major=major,
        minor=minor,
        patch=patch,
    )


def _uapi_dataset():
    dataset = DatasetFactory()
    DatasetDistributionFactory(dataset=dataset, format=UapiFormat())
    return dataset


# Structure names, read from the current version (D-030)


@pytest.mark.django_db
def test_names_of_a_draft_only_dataset_come_from_its_element_rows():
    dataset = _uapi_dataset()
    version = _draft(dataset)
    _model(version, "m-1", "datasets/x/Person", title="Asmuo", description="Žmogus")
    _property(version, "p-1", "m-1", "id", title="Id", description="Kodas")

    assert dataset.get_model_title_list() == ["Asmuo"]
    assert dataset.get_model_name_list() == ["datasets/x/Person"]
    assert dataset.get_property_title_list() == ["Id"]
    assert dataset.get_model_title_description() == ["Žmogus"]
    assert dataset.get_property_title_description() == ["Kodas"]
    assert dataset.serves_dataservice_formats() is True


@pytest.mark.django_db
def test_names_come_from_the_draft_on_a_released_version():
    dataset = _uapi_dataset()
    released = _released(dataset, 1)
    _model(released, "m-old", "datasets/x/Old", title="Senas")
    draft = _draft(dataset, parent=released, major=1, minor=0, patch=0)
    _model(draft, "m-new", "datasets/x/New", title="Naujas")

    assert dataset.get_model_title_list() == ["Naujas"]
    assert dataset.get_model_name_list() == ["datasets/x/New"]


@pytest.mark.django_db
def test_names_come_from_the_highest_released_version_not_an_older_draft():
    dataset = _uapi_dataset()
    released_1 = _released(dataset, 1)
    draft = _draft(dataset, parent=released_1, major=1, minor=0, patch=0)
    _model(draft, "m-1", "datasets/x/One", title="Pirmas")
    released_2 = _released(dataset, 2)
    _model(released_2, "m-2", "datasets/x/Two", title="Antras")

    assert dataset.get_model_title_list() == ["Antras"]
    assert dataset.get_model_name_list() == ["datasets/x/Two"]


@pytest.mark.django_db
def test_a_dataset_with_no_version_has_no_structure_names():
    dataset = _uapi_dataset()

    assert dataset.get_model_title_list() == []
    assert dataset.get_model_name_list() == []
    assert dataset.get_property_title_list() == []
    assert dataset.get_model_title_description() == []
    assert dataset.get_property_title_description() == []
    assert dataset.serves_dataservice_formats() is False


@pytest.mark.django_db
def test_serves_dataservice_formats_needs_a_uapi_distribution():
    dataset = DatasetFactory()
    version = _draft(dataset)
    _model(version, "m-1", "datasets/x/Person")

    assert dataset.serves_dataservice_formats() is False


# DatasetStructure: the title is the catalogue's, the name the header's


def _structure(dataset):
    return DatasetStructure.objects.create(dataset=dataset)


@pytest.mark.django_db
def test_structure_str_shows_the_catalogue_title_without_a_metadata_row():
    dataset = DatasetFactory()
    version = _draft(dataset)
    _header(version, "datasets/gov/x/data")
    dataset.set_current_language("lt")
    dataset.title = "Katalogo pavadinimas"
    dataset.save()

    assert str(_structure(dataset)) == "Katalogo pavadinimas"


@pytest.mark.django_db
def test_a_catalogue_title_edit_shows_at_once_in_the_structure_str():
    dataset = DatasetFactory()
    version = _draft(dataset)
    _header(version, "datasets/gov/x/data")
    structure = _structure(dataset)
    dataset.set_current_language("lt")
    dataset.title = "Pirmas"
    dataset.save()
    assert str(structure) == "Pirmas"

    dataset.title = "Antras"
    dataset.save()

    assert str(structure) == "Antras"


@pytest.mark.django_db
def test_structure_str_falls_back_to_the_name_when_the_title_is_empty():
    dataset = DatasetFactory()
    version = _draft(dataset)
    _header(version, "datasets/gov/x/data")
    dataset.set_current_language("lt")
    dataset.title = ""
    dataset.save()

    assert str(_structure(dataset)) == "datasets/gov/x/data"


@pytest.mark.django_db
def test_structure_url_uses_the_current_version():
    dataset = DatasetFactory()
    released = _released(dataset, 1)
    draft = _draft(dataset, parent=released, major=1, minor=0, patch=0)

    url = _structure(dataset).get_absolute_url()

    assert url == reverse("dataset-structure", kwargs={"pk": dataset.pk, "version_id": draft.pk})


# The dataset page and the list


@pytest.mark.django_db
def test_dataset_page_shows_the_catalogue_title_and_description_without_a_metadata_row(app: DjangoTestApp):
    dataset = _uapi_dataset()
    dataset.set_current_language("lt")
    dataset.title = "Katalogo pavadinimas"
    dataset.description = "Katalogo aprašymas"
    dataset.save()
    version = _draft(dataset)
    _model(version, "m-1", "datasets/zurnalas/Asmuo")

    html = app.get(reverse("dataset-detail", args=[dataset.pk])).follow().text

    assert "Katalogo pavadinimas" in html
    assert "Katalogo aprašymas" in html
    download = reverse(
        "dataset-dynamic-resource-download",
        kwargs={"pk": dataset.pk, "version_id": version.pk, "distribution_name": "zurnalas", "format": "json"},
    )
    assert download in html


@pytest.mark.django_db
def test_home_page_does_not_read_the_legacy_model_table(app: DjangoTestApp):
    dataset = _uapi_dataset()
    version = _draft(dataset)
    _model(version, "m-1", "datasets/x/Person")

    with CaptureQueriesContext(connection) as queries:
        app.get(reverse("home"))

    legacy = [q["sql"] for q in queries.captured_queries if re.search(r'"model"[ ,)]', q["sql"])]
    assert legacy == []


# Sitemap


@pytest.mark.django_db
def test_model_sitemap_lists_the_models_of_open_datasets_from_element_rows():
    dataset = DatasetFactory(status=Dataset.HAS_DATA)
    version = _draft(dataset)
    _model(version, "m-1", "datasets/x/Person", title="Asmuo")
    closed = DatasetFactory(status=Dataset.PLANNED)
    _model(_draft(closed), "m-2", "datasets/x/Closed")

    names = [row.full_name for row in ModelSitemap().items()]

    assert names == ["datasets/x/Person"]


# Catalogue name of a dataset (generate_unique_dataset_name, validate_dataset_name)


@pytest.mark.django_db
def test_generated_name_is_suffixed_when_another_dataset_has_the_name():
    organization = OrganizationFactory(name="datasets/gov/t/")
    dataset = DatasetFactory(organization=organization, title={"lt": "Duomenys", "en": "Data"})
    base = generate_dataset_name(organization, dataset.title)
    other = DatasetFactory(organization=organization)
    _header(_draft(other), base)

    assert generate_unique_dataset_name(organization, dataset) == f"{base}_1"


@pytest.mark.django_db
def test_generated_name_is_the_base_when_no_header_has_it():
    organization = OrganizationFactory(name="datasets/gov/t/")
    dataset = DatasetFactory(organization=organization, title={"lt": "Duomenys", "en": "Data"})

    assert generate_unique_dataset_name(organization, dataset) == generate_dataset_name(organization, dataset.title)


ORG_NAME = "datasets/gov/t/"


@pytest.mark.django_db
def test_name_check_rejects_a_name_a_draft_of_another_dataset_has():
    organization = OrganizationFactory(name=ORG_NAME)
    other = DatasetFactory(organization=organization)
    _header(_draft(other), ORG_NAME + "alfa")
    dataset = DatasetFactory(organization=organization)

    with pytest.raises(ValidationError, match="jau egzistuoja"):
        validate_dataset_name(ORG_NAME + "alfa", dataset, organization)


@pytest.mark.django_db
def test_name_check_rejects_a_name_a_released_header_of_another_dataset_has():
    organization = OrganizationFactory(name=ORG_NAME)
    other = DatasetFactory(organization=organization)
    _header(_released(other, 1), ORG_NAME + "alfa")
    dataset = DatasetFactory(organization=organization)

    with pytest.raises(ValidationError, match="jau egzistuoja"):
        validate_dataset_name(ORG_NAME + "alfa", dataset, organization)


@pytest.mark.django_db
def test_name_check_accepts_the_datasets_own_draft_name():
    organization = OrganizationFactory(name=ORG_NAME)
    dataset = DatasetFactory(organization=organization)
    _header(_draft(dataset), ORG_NAME + "alfa")

    validate_dataset_name(ORG_NAME + "alfa", dataset, organization)


@pytest.mark.django_db
def test_name_check_accepts_an_older_released_name_of_the_datasets_own():
    organization = OrganizationFactory(name=ORG_NAME)
    dataset = DatasetFactory(organization=organization)
    _header(_released(dataset, 1), ORG_NAME + "senas")
    _header(_draft(dataset, parent=None, major=1, minor=0, patch=0), ORG_NAME + "naujas")

    validate_dataset_name(ORG_NAME + "senas", dataset, organization)


@pytest.mark.django_db
def test_name_check_refuses_a_new_dataset_a_name_another_header_has():
    organization = OrganizationFactory(name=ORG_NAME)
    other = DatasetFactory(organization=organization)
    _header(_draft(other), ORG_NAME + "alfa")

    with pytest.raises(ValidationError, match="jau egzistuoja"):
        validate_dataset_name(ORG_NAME + "alfa", None, organization)
    validate_dataset_name(ORG_NAME + "beta", None, organization)
