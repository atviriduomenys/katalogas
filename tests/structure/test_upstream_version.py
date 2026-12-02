"""An APROF version has an upstream version number and no (major, minor, patch) (semantic-layer-aprof 5.7, decided D-094)."""

import datetime

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django_webtest import DjangoTestApp
from webtest import Upload

from tests.structure.helpers import add_header_element
from vitrina.datasets.factories import MANIFEST, DatasetFactory, DCATResourceSubclassFactory
from vitrina.datasets.models import DCATResourceSubclass
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Version
from vitrina.structure.release_checks import ReleaseBlocked, release_problems
from vitrina.structure.semver import VersionNumber
from vitrina.structure.services import (
    create_draft,
    open_root_draft,
    latest_released_version,
    list_order,
    release_draft,
    set_upstream_version,
)
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db

RELEASE_DATE = timezone.make_aware(datetime.datetime.combine(datetime.date(2099, 1, 15), datetime.time.min))


def _aprof() -> DatasetFactory:
    return DatasetFactory(subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.APROF))


def _released_aprof(dataset, upstream: str, released=None) -> Version:
    return VersionFactory(
        dataset=dataset,
        draft=False,
        status=VersionStatus.PRE_RELEASE,
        upstream_version=upstream,
        major=None,
        minor=None,
        patch=None,
        released=released or timezone.now(),
    )


def test_upstream_version_with_numbers_is_rejected():
    dataset = DatasetFactory()

    with pytest.raises(IntegrityError), transaction.atomic():
        VersionFactory(
            dataset=dataset,
            draft=False,
            status=VersionStatus.PRE_RELEASE,
            upstream_version="2.1.1",
            major=1,
            minor=0,
            patch=0,
        )


def test_upstream_version_without_numbers_is_allowed():
    dataset = DatasetFactory()

    version = _released_aprof(dataset, "2.1.1")

    version.refresh_from_db()
    assert (version.major, version.minor, version.patch) == (None, None, None)


def test_same_upstream_version_cannot_be_on_two_versions_of_a_dataset():
    dataset = _aprof()
    released = _released_aprof(dataset, "2.1.1")

    with pytest.raises(IntegrityError), transaction.atomic():
        VersionFactory(
            dataset=dataset,
            parent=released,
            draft=True,
            status=VersionStatus.DRAFT,
            upstream_version="2.1.1",
            major=None,
            minor=None,
            patch=None,
        )


def test_same_upstream_version_is_allowed_on_another_dataset():
    _released_aprof(_aprof(), "2.1.1")

    _released_aprof(_aprof(), "2.1.1")

    assert Version.objects.filter(upstream_version="2.1.1").count() == 2


def test_draft_of_an_aprof_has_no_numbers():
    dataset = _aprof()
    released = _released_aprof(dataset, "2.1.1")

    draft = create_draft(dataset, parent=released)

    assert draft.upstream_version is None
    assert (draft.major, draft.minor, draft.patch) == (None, None, None)


def test_setting_the_upstream_version_clears_the_numbers_of_a_draft():
    dataset = _aprof()
    draft = create_draft(dataset)

    set_upstream_version(draft, "2.1.1")

    draft.refresh_from_db()
    assert draft.upstream_version == "2.1.1"
    assert (draft.major, draft.minor, draft.patch) == (None, None, None)


def test_a_taken_upstream_version_cannot_be_set_on_a_second_draft():
    dataset = _aprof()
    _released_aprof(dataset, "2.1.1")
    draft = create_draft(dataset, parent=_released_aprof(dataset, "2.0.0"))

    with pytest.raises(IntegrityError), transaction.atomic():
        set_upstream_version(draft, "2.1.1")


def test_release_of_an_aprof_shows_the_upstream_version():
    dataset = _aprof()
    draft = create_draft(dataset)
    set_upstream_version(draft, "2.1.1")
    add_header_element(draft, dataset.name)

    release_draft(draft, None, RELEASE_DATE, None)

    draft.refresh_from_db()
    assert draft.draft is False
    assert draft.external_version == "2.1.1"
    assert draft.title == "2.1.1"
    assert draft.label == "2.1.1"
    assert str(draft) == "2.1.1"


def test_unchanged_aprof_draft_can_be_released():
    dataset = _aprof()
    released = _released_aprof(dataset, "2.0.0")
    draft = create_draft(dataset, parent=released)
    set_upstream_version(draft, "2.1.1")
    add_header_element(draft, dataset.name)

    assert release_problems(draft, None) == []


def test_aprof_draft_without_upstream_version_cannot_be_released():
    dataset = _aprof()
    draft = create_draft(dataset)
    add_header_element(draft, dataset.name)

    with pytest.raises(ReleaseBlocked):
        release_draft(draft, None, RELEASE_DATE, None)

    draft.refresh_from_db()
    assert draft.draft is True


def test_latest_released_version_of_an_aprof_is_the_latest_release_date_not_the_number():
    dataset = _aprof()
    later = _released_aprof(dataset, "1.0.0", released=RELEASE_DATE + datetime.timedelta(days=30))
    _released_aprof(dataset, "2.0.0", released=RELEASE_DATE)

    assert latest_released_version(dataset) == later


def test_aprof_versions_are_listed_by_release_date_then_id_with_drafts_last():
    dataset = _aprof()
    later = _released_aprof(dataset, "1.0.0", released=RELEASE_DATE + datetime.timedelta(days=30))
    earlier = _released_aprof(dataset, "2.0.0", released=RELEASE_DATE)
    root = open_root_draft(dataset)
    draft = create_draft(dataset, parent=later)

    listed = list(Version.objects.filter(dataset=dataset).order_by(*list_order(dataset)))

    assert listed == [earlier, later, root, draft]


def test_dataset_versions_still_order_by_number():
    dataset = DatasetFactory()
    VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=2, minor=0, patch=0)
    VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=5, patch=0)

    assert latest_released_version(dataset).number == VersionNumber(2, 0, 0)


def test_label_of_an_aprof_draft_before_its_import_has_no_number():
    dataset = _aprof()
    draft = create_draft(dataset, parent=_released_aprof(dataset, "2.0.0"))

    assert draft.label == "Juodraštis"


def test_aprof_import_form_asks_for_the_upstream_version_and_stores_it(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = _aprof()
    draft = VersionFactory(dataset=dataset)

    resp = app.get(reverse("dataset-structure-import", args=[dataset.pk, draft.pk]))
    form = resp.forms["dataset-structure-form"]
    form["upstream_version"] = "2.1.1"
    form["file"] = Upload("file.csv", MANIFEST.encode())
    form.submit()

    draft.refresh_from_db()
    assert draft.upstream_version == "2.1.1"
    assert (draft.major, draft.minor, draft.patch) == (None, None, None)


def test_aprof_import_refuses_a_number_that_is_taken(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = _aprof()
    _released_aprof(dataset, "2.1.1")
    draft = VersionFactory(dataset=dataset, parent=latest_released_version(dataset))

    resp = app.get(reverse("dataset-structure-import", args=[dataset.pk, draft.pk]))
    form = resp.forms["dataset-structure-form"]
    form["upstream_version"] = "2.1.1"
    form["file"] = Upload("file.csv", MANIFEST.encode())
    resp = form.submit()

    assert "upstream_version" in resp.context["form"].errors
    draft.refresh_from_db()
    assert draft.upstream_version is None


def test_publish_form_of_an_aprof_releases_its_upstream_version(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = _aprof()
    draft = create_draft(dataset)
    set_upstream_version(draft, "2.1.1")
    add_header_element(draft, dataset.name)

    form = app.get(reverse("version-create", args=[dataset.pk, draft.pk])).forms["version-form"]
    assert form["number"].value == "2.1.1"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    resp = form.submit()

    assert resp.status_code == 302
    draft.refresh_from_db()
    assert draft.draft is False
    assert draft.external_version == "2.1.1"


def test_version_page_of_a_released_aprof_shows_its_upstream_version(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = _aprof()
    draft = create_draft(dataset)
    set_upstream_version(draft, "2.1.1")
    add_header_element(draft, dataset.name)
    release_draft(draft, None, RELEASE_DATE, None)

    resp = app.get(reverse("version-detail", args=[dataset.pk, draft.pk]))

    assert resp.status_code == 200
    assert "2.1.1" in resp.text
