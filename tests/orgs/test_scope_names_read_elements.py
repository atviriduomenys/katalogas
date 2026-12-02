"""The organisation API key pages find a dataset by its name in the header rows of the dataset, not in `Metadata`
(task 35-1-09, unit 03, spec 6.2, 6.9, D-032).
"""

from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.helpers import add_header_element, legacy_metadata_row
from vitrina.api.models import ApiKey, ApiScope
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.orgs.factories import OrganizationFactory
from vitrina.orgs.forms import ApiScopeForm
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.users.factories import UserFactory


def _header_dataset(name: str):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    add_header_element(version, name)
    return dataset


def _scope_form(organization, api_key, scope: str) -> ApiScopeForm:
    return ApiScopeForm(organization, api_key, None, data={"scope": scope, "read": True})


def test_scope_of_a_dataset_is_valid_when_a_header_row_has_its_name():
    organization = OrganizationFactory()
    api_key = ApiKey.objects.create(enabled=True)
    _header_dataset("test/header-only")

    form = _scope_form(organization, api_key, "test/header-only")

    assert form.is_valid(), form.errors


def test_scope_of_a_dataset_is_invalid_when_only_a_legacy_row_has_its_name():
    organization = OrganizationFactory()
    api_key = ApiKey.objects.create(enabled=True)
    dataset = DatasetFactory()
    legacy_metadata_row(
        content_type=ContentType.objects.get_for_model(Dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="legacy/only",
    )

    form = _scope_form(organization, api_key, "legacy/only")

    assert not form.is_valid()
    assert "scope" in form.errors


def test_scope_of_a_dataset_gives_the_dataset_to_the_key_scope(app: DjangoTestApp):
    user = UserFactory(is_superuser=True)
    app.set_user(user)
    organization = OrganizationFactory()
    api_key = ApiKey.objects.create(enabled=True)
    dataset = _header_dataset("test/dataset")

    app.post(
        reverse("organization-apikeys-scope-create", args=[organization.pk, api_key.pk]),
        {"scope": "test/dataset", "read": "on"},
    )

    scopes = ApiScope.objects.filter(key=api_key)
    assert set(scopes.values_list("scope", flat=True)) == {
        "spinta_test/dataset_getone",
        "spinta_test/dataset_getall",
        "spinta_test/dataset_search",
    }
    assert set(scopes.values_list("dataset_id", flat=True)) == {dataset.pk}


def test_key_detail_names_the_dataset_of_the_scope_by_its_header_row(app: DjangoTestApp):
    user = UserFactory(is_superuser=True)
    app.set_user(user)
    organization = OrganizationFactory()
    api_key = ApiKey.objects.create(enabled=True)
    dataset = _header_dataset("test/dataset")
    ApiScope.objects.create(key=api_key, scope="spinta_test/dataset_getall", dataset=dataset, enabled=True)

    resp = app.get(reverse("organization-apikeys-detail", args=[organization.pk, api_key.pk]))

    assert resp.context["scopes"]["test/dataset"]["obj"] == dataset
    assert resp.context["scopes"]["test/dataset"]["title"] == dataset.title
