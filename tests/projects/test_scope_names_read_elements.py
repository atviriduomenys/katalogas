"""The project permissions page reads the dataset names and the public properties from the element rows of the current
version, not from `Metadata` (task 35-1-09, unit 03, spec 5.9, 6.9, D-030).
"""

from unittest.mock import Mock, patch
from uuid import uuid4

from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.helpers import add_element_row, add_header_element, legacy_metadata_row
from vitrina.api.models import ApiKey, ApiScope
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.projects.factories import ProjectFactory
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Metadata, Property, PropertyElement
from vitrina.users.factories import UserFactory

PERMISSIONS = ["_getone", "_getall", "_search", "_changes"]


def _draft(dataset: Dataset):
    return VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)


def _add_property(version, name: str, access: str = "public") -> None:
    uuid_ = str(uuid4())
    element = PropertyElement.objects.create(uuid=uuid_, name=name, model_uuid="m-1", access=access)
    add_element_row(version, element, uuid_, name, parent_uuid="m-1")


def _legacy_property(dataset: Dataset, version, name: str) -> None:
    legacy_metadata_row(
        content_type=ContentType.objects.get_for_model(Property),
        object_id=0,
        dataset=dataset,
        name=name,
        access=Metadata.PUBLIC,
        metadata_version=version,
    )


def _superuser(app: DjangoTestApp) -> DjangoTestApp:
    app.set_user(UserFactory(is_superuser=True))
    return app


def _spinta_clients(auth_session: Mock) -> None:
    auth_session.return_value.post.return_value = Mock(
        status_code=200, json=Mock(return_value={"client_id": "client-1", "client_name": "name"})
    )
    auth_session.return_value.patch.return_value = Mock(status_code=200)


def test_existing_key_gets_scopes_of_the_public_properties_of_the_element_rows(app: DjangoTestApp):
    dataset = DatasetFactory()
    version = _draft(dataset)
    add_header_element(version, "test/dataset")
    _add_property(version, "public_field")
    _add_property(version, "private_field", access="private")
    _legacy_property(dataset, version, "legacy_field")
    project = ProjectFactory(datasets=[dataset])
    key = ApiKey.objects.create(project=project, enabled=True)

    _superuser(app).get(reverse("project-permissions-create", args=[project.pk]))

    scopes = set(ApiScope.objects.filter(key=key).values_list("scope", flat=True))
    assert scopes == {f"spinta_public_field{p}" for p in PERMISSIONS}
    assert ApiScope.objects.filter(key=key, dataset=dataset).count() == len(PERMISSIONS)


def test_new_key_gets_scopes_of_the_dataset_name_of_the_header_row(app: DjangoTestApp):
    dataset = DatasetFactory(metadata="legacy/dataset")
    version = _draft(dataset)
    add_header_element(version, "test/dataset")
    project = ProjectFactory(datasets=[dataset])

    with patch("vitrina.projects.views.get_auth_session") as auth_session:
        _spinta_clients(auth_session)
        _superuser(app).get(reverse("project-permissions-create", args=[project.pk]))

    key = ApiKey.objects.get(project=project)
    scopes = set(ApiScope.objects.filter(key=key, dataset=dataset).values_list("scope", flat=True))
    assert scopes == {f"spinta_test/dataset{p}" for p in PERMISSIONS}


def test_new_key_gets_no_scopes_from_a_legacy_dataset_row_alone(app: DjangoTestApp):
    dataset = DatasetFactory(metadata="legacy/dataset")
    project = ProjectFactory(datasets=[dataset])

    with patch("vitrina.projects.views.get_auth_session") as auth_session:
        _spinta_clients(auth_session)
        _superuser(app).get(reverse("project-permissions-create", args=[project.pk]))

    assert not ApiScope.objects.filter(dataset=dataset).exists()


def test_new_key_gets_the_name_of_the_current_version_only(app: DjangoTestApp):
    dataset = DatasetFactory()
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, major=1)
    add_header_element(released, "test/old")
    current = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, major=2)
    add_header_element(current, "test/new")
    project = ProjectFactory(datasets=[dataset])

    with patch("vitrina.projects.views.get_auth_session") as auth_session:
        _spinta_clients(auth_session)
        _superuser(app).get(reverse("project-permissions-create", args=[project.pk]))

    key = ApiKey.objects.get(project=project)
    scopes = set(ApiScope.objects.filter(key=key, dataset=dataset).values_list("scope", flat=True))
    assert scopes == {f"spinta_test/new{p}" for p in PERMISSIONS}
