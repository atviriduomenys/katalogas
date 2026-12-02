import pytest
from django.urls import reverse
from django_webtest import DjangoTestApp
from filer.models import File
from webtest import Upload

from vitrina.datasets.factories import DCATResourceSubclassFactory, DatasetFactory, DatasetServiceFactory
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.orgs.factories import OrganizationFactory
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.factories import FileFormat
from vitrina.resources.models import DatasetDistribution
from vitrina.structure.factories import ModelFactory
from vitrina.users.factories import UserFactory

YAML_SCHEMA = b"openapi: 3.0.0\ninfo:\n  title: Test\n  version: 1.0.0\npaths: {}\n"
WSDL_SCHEMA = b'<?xml version="1.0"?>\n<definitions xmlns="http://schemas.xmlsoap.org/wsdl/"/>\n'
XSD_SCHEMA = b'<?xml version="1.0"?>\n<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>\n'
HTML_BODY = b"<!DOCTYPE html><html><body><script>alert(1)</script></body></html>\n"


def _distribution_change_url(resource, is_versioned: bool) -> str:
    if is_versioned:
        ModelFactory(dataset=resource.dataset, distribution=resource)
        return reverse("resource-change", kwargs={"pk": resource.id, "version_id": resource.metadata_version.pk})
    return reverse("resource-change-no-version", kwargs={"pk": resource.id})


@pytest.mark.django_db
@pytest.mark.parametrize("is_versioned", [True, False])
def test_distribution_schema_file_is_attached_downloaded_and_replaced(app: DjangoTestApp, is_versioned: bool):
    resource = DatasetDistributionFactory(title="base title", description="base description")
    change_url = _distribution_change_url(resource, is_versioned)
    app.set_user(UserFactory(is_staff=True))

    form = app.get(change_url).forms["resource-form"]
    form["schema_file"] = Upload("service.wsdl", WSDL_SCHEMA, "application/xml")
    assert form.submit().status_code == 302
    resource.refresh_from_db()
    first_file = resource.schema_file
    assert first_file is not None
    assert first_file.original_filename == "service.wsdl"

    detail = app.get(
        reverse("resource-detail-no-version", kwargs={"pk": resource.dataset.pk, "resource_id": resource.pk})
    )
    assert detail.html.find(id="schema-file") is not None
    download = app.get(
        reverse(
            "dataset-distribution-schema-file-download",
            kwargs={"pk": resource.dataset.pk, "distribution_id": resource.pk},
        )
    )
    assert download.headers["Content-Disposition"].startswith("attachment")
    assert b"".join(download.app_iter) == WSDL_SCHEMA

    form = app.get(change_url).forms["resource-form"]
    form["schema_file"] = Upload("schema.xsd", XSD_SCHEMA, "application/xml")
    assert form.submit().status_code == 302
    resource.refresh_from_db()
    assert resource.schema_file.original_filename == "schema.xsd"
    assert not File.objects.filter(pk=first_file.pk).exists()


@pytest.mark.django_db
def test_distribution_schema_file_rejected_type_changes_nothing(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description")
    change_url = _distribution_change_url(resource, is_versioned=False)
    app.set_user(UserFactory(is_staff=True))
    files_before = File.objects.count()

    form = app.get(change_url).forms["resource-form"]
    form["schema_file"] = Upload("page.html", HTML_BODY, "text/html")
    response = form.submit()

    assert response.status_code == 200
    resource.refresh_from_db()
    assert resource.schema_file is None
    assert File.objects.count() == files_before


@pytest.mark.django_db
def test_distribution_schema_file_not_changed_on_released_version(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description")
    change_url = _distribution_change_url(resource, is_versioned=True)
    app.set_user(UserFactory(is_staff=True))
    form = app.get(change_url).forms["resource-form"]
    version = resource.metadata_version
    version.draft = False
    version.save()

    form["schema_file"] = Upload("openapi.yaml", YAML_SCHEMA, "application/yaml")
    form.submit()

    assert DatasetDistribution.objects.get(pk=resource.pk).schema_file is None


@pytest.mark.django_db
def test_distribution_no_version_url_on_released_row_changes_nothing(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description")
    ModelFactory(dataset=resource.dataset, distribution=resource)
    resource.refresh_from_db()
    version = resource.metadata_version
    change_url = reverse("resource-change-no-version", kwargs={"pk": resource.id})
    app.set_user(UserFactory(is_staff=True))
    form = app.get(change_url).forms["resource-form"]
    version.draft = False
    version.save()
    assert app.get(change_url).status_code == 302

    form["schema_file"] = Upload("openapi.yaml", YAML_SCHEMA, "application/yaml")
    form["title"] = "changed title"
    form.submit()

    resource.refresh_from_db()
    assert resource.schema_file is None
    assert resource.title == "base title"


def _fill_service_form(form) -> None:
    form["title"] = "Service with schema"
    form["name"] = "service_schema"
    form["tags"] = "tag1"


@pytest.mark.django_db
def test_service_schema_file_is_attached_downloaded_and_replaced(app: DjangoTestApp):
    org = OrganizationFactory()
    subclass = DCATResourceSubclassFactory(name=DCATResourceSubclass.SERVICE)
    dataset = DatasetServiceFactory(
        organization=org,
        subclass=subclass,
        is_public=False,
        endpoint_url="https://api.example.com",
        endpoint_description="https://api.example.com/spec",
    )
    app.set_user(UserFactory(is_staff=True))
    url = reverse("dcat-dataset-update", kwargs={"organization_id": org.pk, "dataset_id": dataset.pk})

    form = app.get(url).forms["wizard-fragment-form"]
    _fill_service_form(form)
    form["schema_file"] = Upload("openapi.yaml", YAML_SCHEMA, "application/yaml")
    form.submit()
    dataset.refresh_from_db()
    first_file = dataset.schema_file
    assert first_file is not None
    assert first_file.original_filename == "openapi.yaml"

    detail = app.get(reverse("dataset-detail", kwargs={"pk": dataset.pk})).follow()
    assert detail.html.find(id="schema-file") is not None
    download = app.get(reverse("dataset-schema-file-download", kwargs={"pk": dataset.pk}))
    assert download.headers["Content-Disposition"].startswith("attachment")
    assert b"".join(download.app_iter) == YAML_SCHEMA

    form = app.get(url).forms["wizard-fragment-form"]
    _fill_service_form(form)
    form["schema_file"] = Upload("openapi.json", b'{"openapi": "3.0.0"}', "application/json")
    form.submit()
    dataset.refresh_from_db()
    assert dataset.schema_file.original_filename == "openapi.json"
    assert not File.objects.filter(pk=first_file.pk).exists()


@pytest.mark.django_db
def test_service_schema_file_rejected_type_changes_nothing(app: DjangoTestApp):
    org = OrganizationFactory()
    subclass = DCATResourceSubclassFactory(name=DCATResourceSubclass.SERVICE)
    dataset = DatasetServiceFactory(
        organization=org,
        subclass=subclass,
        is_public=False,
        endpoint_url="https://api.example.com",
        endpoint_description="https://api.example.com/spec",
    )
    app.set_user(UserFactory(is_staff=True))
    url = reverse("dcat-dataset-update", kwargs={"organization_id": org.pk, "dataset_id": dataset.pk})
    files_before = File.objects.count()

    form = app.get(url).forms["wizard-fragment-form"]
    _fill_service_form(form)
    form["schema_file"] = Upload("page.html", HTML_BODY, "text/html")
    form.submit()

    dataset.refresh_from_db()
    assert dataset.schema_file is None
    assert File.objects.count() == files_before


def _legacy_service_dataset(org) -> Dataset:
    subclass = DCATResourceSubclassFactory(name=DCATResourceSubclass.SERVICE)
    return DatasetServiceFactory(
        organization=org,
        subclass=subclass,
        is_public=False,
        endpoint_url="https://api.example.com",
        endpoint_description="https://api.example.com/spec",
    )


@pytest.mark.django_db
def test_data_service_edit_page_attaches_and_replaces_schema_file(app: DjangoTestApp):
    org = OrganizationFactory()
    dataset = _legacy_service_dataset(org)
    app.set_user(UserFactory(is_staff=True))
    url = reverse("dataset-change", kwargs={"pk": dataset.pk})

    form = app.get(url).forms["dataset-form"]
    form["schema_file"] = Upload("openapi.yaml", YAML_SCHEMA, "application/yaml")
    assert form.submit().status_code == 302
    dataset.refresh_from_db()
    first_file = dataset.schema_file
    assert first_file is not None
    assert first_file.original_filename == "openapi.yaml"

    detail = app.get(reverse("dataset-detail", kwargs={"pk": dataset.pk})).follow()
    assert detail.html.find(id="schema-file") is not None

    form = app.get(url).forms["dataset-form"]
    form["schema_file"] = Upload("openapi.json", b'{"openapi": "3.0.0"}', "application/json")
    assert form.submit().status_code == 302
    dataset.refresh_from_db()
    assert dataset.schema_file.original_filename == "openapi.json"
    assert not File.objects.filter(pk=first_file.pk).exists()


@pytest.mark.django_db
def test_data_service_edit_page_rejected_type_changes_nothing(app: DjangoTestApp):
    org = OrganizationFactory()
    dataset = _legacy_service_dataset(org)
    app.set_user(UserFactory(is_staff=True))
    files_before = File.objects.count()

    form = app.get(reverse("dataset-change", kwargs={"pk": dataset.pk})).forms["dataset-form"]
    form["schema_file"] = Upload("page.html", HTML_BODY, "text/html")
    response = form.submit()

    assert response.status_code == 200
    dataset.refresh_from_db()
    assert dataset.schema_file is None
    assert File.objects.count() == files_before


@pytest.mark.django_db
@pytest.mark.parametrize(
    "subclass_name",
    [
        DCATResourceSubclass.DATASET,
        DCATResourceSubclass.CATALOG,
        DCATResourceSubclass.INFORMATION_SYSTEM,
        DCATResourceSubclass.SERIES,
    ],
)
def test_other_dataset_types_edit_page_has_no_schema_file(app: DjangoTestApp, subclass_name: str):
    org = OrganizationFactory()
    dataset = DatasetFactory(organization=org, subclass=DCATResourceSubclassFactory(name=subclass_name))
    app.set_user(UserFactory(is_staff=True))

    form = app.get(reverse("dataset-change", kwargs={"pk": dataset.pk})).forms["dataset-form"]

    assert "schema_file" not in form.fields


@pytest.mark.django_db
def test_distribution_schema_replacement_with_other_error_keeps_old_schema(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description")
    change_url = _distribution_change_url(resource, is_versioned=False)
    app.set_user(UserFactory(is_staff=True))
    form = app.get(change_url).forms["resource-form"]
    form["schema_file"] = Upload("service.wsdl", WSDL_SCHEMA, "application/xml")
    assert form.submit().status_code == 302
    resource.refresh_from_db()
    first_file = resource.schema_file
    files_before = File.objects.count()

    form = app.get(change_url).forms["resource-form"]
    form["schema_file"] = Upload("schema.xsd", XSD_SCHEMA, "application/xml")
    form["download_url"] = "not a url"
    response = form.submit()

    assert response.status_code == 200
    resource.refresh_from_db()
    assert resource.schema_file == first_file
    assert File.objects.filter(pk=first_file.pk).exists()
    assert File.objects.count() == files_before


@pytest.mark.django_db
def test_distribution_first_schema_with_other_error_creates_nothing(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description")
    change_url = _distribution_change_url(resource, is_versioned=False)
    app.set_user(UserFactory(is_staff=True))
    files_before = File.objects.count()

    form = app.get(change_url).forms["resource-form"]
    form["schema_file"] = Upload("service.wsdl", WSDL_SCHEMA, "application/xml")
    form["download_url"] = "not a url"
    response = form.submit()

    assert response.status_code == 200
    resource.refresh_from_db()
    assert resource.schema_file is None
    assert File.objects.count() == files_before


@pytest.mark.django_db
def test_data_service_schema_replacement_with_other_error_keeps_old_schema(app: DjangoTestApp):
    org = OrganizationFactory()
    dataset = _legacy_service_dataset(org)
    app.set_user(UserFactory(is_staff=True))
    url = reverse("dataset-change", kwargs={"pk": dataset.pk})
    form = app.get(url).forms["dataset-form"]
    form["schema_file"] = Upload("openapi.yaml", YAML_SCHEMA, "application/yaml")
    assert form.submit().status_code == 302
    dataset.refresh_from_db()
    first_file = dataset.schema_file
    files_before = File.objects.count()

    form = app.get(url).forms["dataset-form"]
    form["schema_file"] = Upload("openapi.json", b'{"openapi": "3.0.0"}', "application/json")
    form["endpoint_url"] = "not a url"
    response = form.submit()

    assert response.status_code == 200
    dataset.refresh_from_db()
    assert dataset.schema_file == first_file
    assert File.objects.count() == files_before


@pytest.mark.django_db
def test_dcat_service_schema_replacement_with_other_error_keeps_old_schema(app: DjangoTestApp):
    org = OrganizationFactory()
    dataset = _legacy_service_dataset(org)
    app.set_user(UserFactory(is_staff=True))
    url = reverse("dcat-dataset-update", kwargs={"organization_id": org.pk, "dataset_id": dataset.pk})
    form = app.get(url).forms["wizard-fragment-form"]
    _fill_service_form(form)
    form["schema_file"] = Upload("openapi.yaml", YAML_SCHEMA, "application/yaml")
    form.submit()
    dataset.refresh_from_db()
    first_file = dataset.schema_file
    files_before = File.objects.count()

    form = app.get(url).forms["wizard-fragment-form"]
    _fill_service_form(form)
    form["schema_file"] = Upload("openapi.json", b'{"openapi": "3.0.0"}', "application/json")
    form["endpoint_url"] = "not a url"
    response = form.submit()

    assert response.status_code == 200
    dataset.refresh_from_db()
    assert dataset.schema_file == first_file
    assert File.objects.count() == files_before


@pytest.mark.django_db
def test_distribution_created_with_schema_file_keeps_it(app: DjangoTestApp):
    dataset = DatasetFactory()
    file_format = FileFormat(extension="URL")
    app.set_user(UserFactory(is_staff=True, organization=dataset.organization))
    form = app.get(reverse("resource-add", kwargs={"pk": dataset.pk})).forms["resource-form"]
    form["title"] = "Added title"
    form["description"] = "Added description"
    form["format"] = file_format.id
    form["download_url"] = "http://www.google.lt"
    form["level"] = 1
    form["schema_file"] = Upload("service.wsdl", WSDL_SCHEMA, "application/xml")
    assert form.submit().status_code == 302

    resource = DatasetDistribution.objects.get()
    assert resource.schema_file.original_filename == "service.wsdl"


@pytest.mark.django_db
def test_distribution_schema_file_cleared_deletes_the_file(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description")
    change_url = _distribution_change_url(resource, is_versioned=False)
    app.set_user(UserFactory(is_staff=True))
    form = app.get(change_url).forms["resource-form"]
    form["schema_file"] = Upload("service.wsdl", WSDL_SCHEMA, "application/xml")
    assert form.submit().status_code == 302
    resource.refresh_from_db()
    first_file = resource.schema_file

    form = app.get(change_url).forms["resource-form"]
    form["schema_file-clear"] = True
    assert form.submit().status_code == 302

    resource.refresh_from_db()
    assert resource.schema_file is None
    assert not File.objects.filter(pk=first_file.pk).exists()
