"""The scope choices of an agreement are the names of the header rows of the dataset's current version, not `Metadata`
(task 35-1-09, unit 03, spec 5.9, 6.9, D-030).
"""

import pytest
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.helpers import add_header_element
from vitrina.datasets.factories import DatasetFactory
from vitrina.orgs.factories import OrganizationFactory
from vitrina.orgs.models import Organization
from vitrina.projects.factories import ProjectFactory
from vitrina.smart_contracts.factories import AgreementFactory
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.orgs.factories import ViispRepresentativeFactory


def _scope_values(app: DjangoTestApp, project) -> set[str]:
    response = app.get(reverse("project-agreement-create", args=[project.pk]))
    return {box["value"] for box in response.html.select('input[name="form-0-scopes"]')}


@pytest.fixture
def representative_app(app: DjangoTestApp, organization: Organization) -> DjangoTestApp:
    representative = ViispRepresentativeFactory(content_object=organization, can_make_agreements=True)
    app.set_user(representative.user)
    return app


def test_scope_choices_come_from_the_header_row_of_the_current_version(
    representative_app: DjangoTestApp, organization: Organization
):
    dataset = DatasetFactory(organization=organization, metadata="test/legacy")
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    add_header_element(version, "test/current")
    project = ProjectFactory(datasets=[dataset], organization=organization)

    scopes = _scope_values(representative_app, project)

    assert scopes == {f"uapi:/test/current/{action}" for action in (":getall", ":search", ":select")}


def test_scope_choices_are_the_names_of_the_latest_version(
    representative_app: DjangoTestApp, organization: Organization
):
    dataset = DatasetFactory(organization=organization, metadata="")
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, major=1)
    add_header_element(released, "test/old")
    newer = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, major=2)
    add_header_element(newer, "test/new")
    project = ProjectFactory(datasets=[dataset], organization=organization)

    scopes = _scope_values(representative_app, project)

    assert scopes == {f"uapi:/test/new/{action}" for action in (":getall", ":search", ":select")}


def test_no_agreement_form_for_a_dataset_with_only_a_legacy_row(
    representative_app: DjangoTestApp, organization: Organization
):
    dataset = DatasetFactory(organization=organization, metadata="test/legacy")
    project = ProjectFactory(datasets=[dataset], organization=organization)

    response = representative_app.get(reverse("project-agreement-create", args=[project.pk]))

    assert response.status_code == 302
    assert response.url == reverse("project-agreement-list", args=[project.pk])


def test_no_scope_choices_for_a_dataset_already_under_agreement_of_its_organization(
    representative_app: DjangoTestApp, organization: Organization
):
    other = OrganizationFactory()
    dataset = DatasetFactory(organization=other)
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    add_header_element(version, "test/other")
    project = ProjectFactory(datasets=[dataset], organization=organization)
    AgreementFactory(project=project, assigner=other)

    response = representative_app.get(reverse("project-agreement-create", args=[project.pk]))

    assert response.status_code == 302
