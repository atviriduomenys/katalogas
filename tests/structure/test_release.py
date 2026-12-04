"""Releasing a draft turns its row into the released version, in place (spec 5.4, 6.5, 6.8 Phase 2)."""

from __future__ import annotations

import datetime
from unittest.mock import patch

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django_webtest import DjangoTestApp

from tests.structure.helpers import add_header_element
from tests.structure.test_manifest import _version
from tests.structure.test_release_checks import _row_of_kind
from vitrina.datasets.factories import DatasetFactory, DCATResourceSubclassFactory
from vitrina.datasets.models import DCATResourceSubclass
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.release_checks import ReleaseBlocked
from vitrina.structure.models import Manifest, ManifestState, Metadata, Model, Property, Version
from vitrina.structure.semver import VersionNumber
from vitrina.structure.services import (
    FrozenVersionError,
    _write_legacy_element,
    create_draft,
    release_draft,
)
from vitrina.datasets import structure as struct
from vitrina.users.factories import UserFactory

BASIC = ("models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description")
RELEASE_DATE = timezone.make_aware(datetime.datetime.combine(datetime.date(2099, 1, 15), datetime.time.min))


def _element_counts(dataset) -> dict:
    return {
        "metadata": list(Metadata.objects.filter(dataset=dataset).order_by("pk").values_list("pk", "metadata_version")),
        "model": Model.objects.filter(dataset=dataset).count(),
        "property": Property.objects.filter(model__dataset=dataset).count(),
    }


def _released(dataset, major: int, minor: int, patch: int) -> Version:
    return VersionFactory(
        dataset=dataset,
        draft=False,
        status=VersionStatus.PRE_RELEASE,
        major=major,
        minor=minor,
        patch=patch,
        released=timezone.now(),
    )


@pytest.mark.django_db
def test_release_keeps_the_row_and_its_id():
    version = _version(*BASIC)
    dataset = version.dataset

    release_draft(version, VersionNumber(1, 2, 0), RELEASE_DATE, "First release")

    version.refresh_from_db()
    assert Version.objects.filter(dataset=dataset).count() == 1
    assert version.draft is False
    assert version.number == VersionNumber(1, 2, 0)
    assert version.external_version == "1.2.0"
    assert version.released == RELEASE_DATE
    assert version.description == "First release"
    assert version.status == VersionStatus.PRE_RELEASE
    assert version.label == "1.2.0"


@pytest.mark.django_db
def test_release_copies_no_rows():
    version = _version(*BASIC)
    dataset = version.dataset
    before = _element_counts(dataset)

    release_draft(version, VersionNumber(1, 0, 0), RELEASE_DATE, None)

    assert _element_counts(dataset) == before


@pytest.mark.django_db
def test_release_builds_the_manifest_of_the_released_version():
    version = _version(*BASIC)

    release_draft(version, VersionNumber(1, 0, 0), RELEASE_DATE, None)

    manifest = Manifest.objects.get(version=version)
    assert manifest.stale is False
    assert manifest.state == ManifestState.DONE
    # A released version is named by its major number in the Manifest (manifest.py `_dataset`).
    assert any(name.endswith("/1") for name in manifest.document["dataset"])


@pytest.mark.django_db
def test_failing_build_rolls_the_release_back():
    version = _version(*BASIC)

    with patch("vitrina.structure.manifest_build.build_manifest", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            release_draft(version, VersionNumber(1, 0, 0), RELEASE_DATE, "Note")

    version.refresh_from_db()
    assert version.draft is True
    assert version.released is None
    assert version.description is None
    assert version.external_version is None
    assert (version.major, version.minor, version.patch) == (0, 0, 0)


@pytest.mark.django_db
def test_released_version_rejects_writes():
    version = _version(*BASIC)
    release_draft(version, VersionNumber(1, 0, 0), RELEASE_DATE, None)
    model = Model.objects.filter(metadata_version=version).first()
    before = _element_counts(version.dataset)

    with pytest.raises(FrozenVersionError):
        _write_legacy_element(struct.Metadata(), model, version)

    assert _element_counts(version.dataset) == before


@pytest.mark.django_db
def test_releasing_a_draft_on_a_taken_number_is_rejected():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = create_draft(dataset, parent=released)

    with pytest.raises(ReleaseBlocked) as blocked:
        release_draft(draft, VersionNumber(1, 0, 0), RELEASE_DATE, None)

    assert "number" in [problem.field for problem in blocked.value.problems]
    draft.refresh_from_db()
    assert draft.draft is True


@pytest.mark.django_db
def test_taken_number_is_caught_by_the_constraint_when_the_check_is_skipped():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = create_draft(dataset, parent=released)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Version.objects.filter(pk=draft.pk).update(draft=False, major=1, minor=0, patch=0)

    draft.refresh_from_db()
    assert draft.draft is True


@pytest.mark.django_db
def test_publish_form_has_number_release_date_and_note_only(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = _version(*BASIC)

    form = app.get(reverse("version-create", args=[version.dataset.pk, version.pk])).forms["version-form"]

    assert {"number", "released", "description"} <= set(form.fields)
    assert "version_type" not in form.fields
    assert "related_version" not in form.fields
    assert "metadata" not in form.fields


@pytest.mark.django_db
def test_publish_releases_an_information_system_draft_with_a_number(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory(subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.INFORMATION_SYSTEM))
    draft = create_draft(dataset)
    add_header_element(draft, dataset.name)
    _row_of_kind(draft, ChangeKind.PATCH, uuid="draft")

    form = app.get(reverse("version-create", args=[dataset.pk, draft.pk])).forms["version-form"]
    form["number"] = "1.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    resp = form.submit()

    assert resp.status_code == 302
    draft.refresh_from_db()
    assert draft.draft is False
    assert draft.external_version == "1.0.0"


@pytest.mark.django_db
def test_publish_root_draft_suggests_1_0_0(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = _version(*BASIC)

    form = app.get(reverse("version-create", args=[version.dataset.pk, version.pk])).forms["version-form"]

    assert form["number"].value == "1.0.0"


@pytest.mark.django_db
def test_publish_releases_the_draft_in_place(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = _version(*BASIC)
    dataset = version.dataset
    before = _element_counts(dataset)

    form = app.get(reverse("version-create", args=[dataset.pk, version.pk])).forms["version-form"]
    form["number"] = "1.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    form["description"] = "Release note"
    resp = form.submit()

    assert resp.status_code == 302
    assert resp.location.endswith(reverse("dataset-structure", args=[dataset.pk, version.pk]))
    version.refresh_from_db()
    assert version.draft is False
    assert version.external_version == "1.0.0"
    assert version.description == "Release note"
    assert Version.objects.filter(dataset=dataset).count() == 1
    assert _element_counts(dataset) == before


@pytest.mark.django_db
@pytest.mark.parametrize("number", ["1.2", "a.b.c", "1.2.3-rc1", "1.2.3+b1", "01.2.3"])
def test_publish_rejects_a_number_that_is_not_major_minor_patch(app: DjangoTestApp, number: str):
    app.set_user(UserFactory(is_staff=True))
    version = _version(*BASIC)

    form = app.get(reverse("version-create", args=[version.dataset.pk, version.pk])).forms["version-form"]
    form["number"] = number
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    resp = form.submit()

    assert "number" in resp.context["form"].errors
    version.refresh_from_db()
    assert version.draft is True


@pytest.mark.django_db
def test_publish_shows_error_when_number_is_already_released(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = create_draft(dataset, parent=released)

    form = app.get(reverse("version-create", args=[dataset.pk, draft.pk])).forms["version-form"]
    form["number"] = "1.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    resp = form.submit()

    assert list(resp.context["form"].errors["number"]) == ["Tokia versija jau išleista."]
    draft.refresh_from_db()
    assert draft.draft is True


@pytest.mark.django_db
def test_publish_shows_error_and_keeps_the_draft_when_build_fails(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = _version(*BASIC)

    form = app.get(reverse("version-create", args=[version.dataset.pk, version.pk])).forms["version-form"]
    form["number"] = "1.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    with patch("vitrina.structure.manifest_build.build_manifest", side_effect=RuntimeError("boom")):
        resp = form.submit()

    assert resp.status_code == 200
    assert resp.context["form"].non_field_errors()
    version.refresh_from_db()
    assert version.draft is True


@pytest.mark.django_db
def test_publish_released_date_earlier_than_two_weeks(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = _version(*BASIC)

    form = app.get(reverse("version-create", args=[version.dataset.pk, version.pk])).forms["version-form"]
    form["number"] = "1.0.0"
    form["released"] = datetime.date.today()
    resp = form.submit()

    assert list(resp.context["form"].errors.values()) == [["Versija gali įsigalioti ne anksčiau kaip po 2 savaičių."]]


@pytest.mark.django_db
def test_publish_released_date_earlier_than_last_version(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    previous = _released(dataset, 1, 0, 0)
    previous.released = timezone.now() + datetime.timedelta(days=20)
    previous.save()
    draft = create_draft(dataset, parent=previous)
    add_header_element(draft, dataset.name)
    _row_of_kind(draft, ChangeKind.PATCH)

    form = app.get(reverse("version-create", args=[dataset.pk, draft.pk])).forms["version-form"]
    form["number"] = "2.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=15)
    resp = form.submit()

    assert list(resp.context["form"].errors.values()) == [["Versija negali įsigalioti anksčiau už praėjusią versiją."]]


@pytest.mark.django_db
def test_publish_form_opens_for_a_draft(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = _version(*BASIC)

    resp = app.get(reverse("version-create", args=[version.dataset.pk, version.pk]))

    assert "version-form" in resp.forms


@pytest.mark.django_db
def test_released_version_publish_form_redirects(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = VersionFactory(status=VersionStatus.PRE_RELEASE)

    resp = app.get(reverse("version-create", args=[version.dataset.pk, version.pk]), expect_errors=True)

    assert resp.status_code == 302
    assert resp.location == version.dataset.get_absolute_url()
