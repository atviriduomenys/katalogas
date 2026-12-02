"""The resource form refuses a rename to a name the draft holds (spec 6.2, D-049)."""

import pytest
from django import forms
from django.urls import reverse
from django_webtest import DjangoTestApp
from filer.models import File
from webtest import Upload

from tests.structure.helpers import add_distribution_element
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import DCATResourceSubclass
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.forms import DatasetResourceForm
from vitrina.structure.factories import get_or_create_root_draft
from vitrina.users.factories import UserFactory


def _form(dataset, resource, name: str) -> DatasetResourceForm:
    return DatasetResourceForm(dataset, instance=resource, data={"name": name, "status": "", "access": ""})


@pytest.mark.django_db
def test_rename_to_a_name_the_draft_holds_is_a_form_error():
    dataset = DatasetFactory()
    draft = get_or_create_root_draft(dataset)
    add_distribution_element(draft, "held")
    resource = DatasetDistributionFactory(dataset=dataset, name="mine", metadata_version=draft)
    resource.element_uuid = add_distribution_element(draft, "mine").uuid
    resource.save(update_fields=["element_uuid"])

    form = _form(dataset, resource, "held")

    form.is_valid()
    assert "name" in form.errors


@pytest.mark.django_db
def test_rename_to_its_own_name_is_accepted():
    dataset = DatasetFactory()
    draft = get_or_create_root_draft(dataset)
    row = add_distribution_element(draft, "mine")
    resource = DatasetDistributionFactory(dataset=dataset, name="mine", metadata_version=draft, element_uuid=row.uuid)

    form = _form(dataset, resource, "mine")

    form.is_valid()
    assert "name" not in form.errors


CSV_FILE = b"a,b\n1,2\n"


@pytest.mark.django_db
def test_distribution_file_replacement_with_other_error_keeps_old_file(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description")
    change_url = reverse("resource-change-no-version", kwargs={"pk": resource.id})
    app.set_user(UserFactory(is_staff=True))
    form = app.get(change_url).forms["resource-form"]
    form["file"] = Upload("data.csv", CSV_FILE, "text/csv")
    assert form.submit().status_code == 302
    resource.refresh_from_db()
    first_file = resource.file
    files_before = File.objects.count()

    form = app.get(change_url).forms["resource-form"]
    form["file"] = Upload("other.csv", CSV_FILE, "text/csv")
    form["download_url"] = "not a url"
    response = form.submit()

    assert response.status_code == 200
    resource.refresh_from_db()
    assert resource.file == first_file
    assert File.objects.filter(pk=first_file.pk).exists()
    assert File.objects.count() == files_before


@pytest.mark.django_db
def test_distribution_first_file_with_other_error_creates_nothing(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description", file=None)
    change_url = reverse("resource-change-no-version", kwargs={"pk": resource.id})
    app.set_user(UserFactory(is_staff=True))
    files_before = File.objects.count()

    form = app.get(change_url).forms["resource-form"]
    form["file"] = Upload("data.csv", CSV_FILE, "text/csv")
    form["download_url"] = "not a url"
    response = form.submit()

    assert response.status_code == 200
    resource.refresh_from_db()
    assert resource.file is None
    assert File.objects.count() == files_before


@pytest.mark.django_db
def test_distribution_file_replacement_deletes_old_file(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description")
    change_url = reverse("resource-change-no-version", kwargs={"pk": resource.id})
    app.set_user(UserFactory(is_staff=True))
    form = app.get(change_url).forms["resource-form"]
    form["file"] = Upload("data.csv", CSV_FILE, "text/csv")
    assert form.submit().status_code == 302
    resource.refresh_from_db()
    first_file = resource.file

    form = app.get(change_url).forms["resource-form"]
    form["file"] = Upload("other.csv", CSV_FILE, "text/csv")
    assert form.submit().status_code == 302

    resource.refresh_from_db()
    assert resource.file.original_filename == "other.csv"
    assert not File.objects.filter(pk=first_file.pk).exists()


@pytest.mark.django_db
def test_distribution_upload_with_download_url_is_rejected(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description", file=None)
    change_url = reverse("resource-change-no-version", kwargs={"pk": resource.id})
    app.set_user(UserFactory(is_staff=True))
    files_before = File.objects.count()

    form = app.get(change_url).forms["resource-form"]
    form["file"] = Upload("data.csv", CSV_FILE, "text/csv")
    form["download_url"] = "http://example.com/data.csv"
    response = form.submit()

    assert response.status_code == 200
    resource.refresh_from_db()
    assert resource.file is None
    assert File.objects.count() == files_before


@pytest.mark.django_db
def test_distribution_first_file_alone_is_accepted(app: DjangoTestApp):
    resource = DatasetDistributionFactory(title="base title", description="base description", file=None)
    change_url = reverse("resource-change-no-version", kwargs={"pk": resource.id})
    app.set_user(UserFactory(is_staff=True))

    form = app.get(change_url).forms["resource-form"]
    form["file"] = Upload("data.csv", CSV_FILE, "text/csv")
    assert form.submit().status_code == 302

    resource.refresh_from_db()
    assert resource.file.original_filename == "data.csv"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("subclass_name", "shown"),
    [
        (DCATResourceSubclass.CATALOG, True),
        (DCATResourceSubclass.APROF, True),
        (DCATResourceSubclass.DATASET, False),
        (DCATResourceSubclass.INFORMATION_SYSTEM, False),
    ],
)
def test_imported_checkbox_is_shown_for_a_catalog_and_an_aprof_only(subclass_name: str, shown: bool):
    dataset = DatasetFactory(subclass=DCATResourceSubclass.objects.get(name=subclass_name))

    form = DatasetResourceForm(dataset)

    assert isinstance(form.fields["imported"].widget, forms.HiddenInput) is not shown
