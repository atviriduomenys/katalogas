"""Ending support for a MAJOR version of a UAPI data service (spec 6.10, 6.2)."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone
from django_webtest import DjangoTestApp

from tests.structure.test_release_checks import _draft_with_rows, _messages
from tests.structure.test_service_membership import _legacy_service, _released, _uapi_service
from vitrina.datasets.factories import DatasetFactory
from vitrina.structure.models import Version
from vitrina.structure.release_checks import ReleaseBlocked, release_problems
from vitrina.structure.semver import VersionNumber
from vitrina.structure.services import SupportEndRefused, create_draft, end_support, is_major_unsupported, release_draft
from vitrina.users.factories import UserFactory

RELEASE_DATE = timezone.make_aware(datetime.datetime.combine(datetime.date(2099, 1, 15), datetime.time.min))
UNSUPPORTED = "Pagrindinės versijos %s palaikymas nutrauktas. Išleiskite naują pagrindinę versiją."


def _discontinued(version: Version) -> datetime.date | None:
    version.refresh_from_db()
    return version.discontinued


@pytest.mark.django_db
def test_ending_support_sets_discontinued_on_every_released_version_of_the_major():
    service = _uapi_service()
    first = _released(service, 1, 0, 0)
    first_minor = _released(service, 1, 1, 0)

    end_support(service, 1)

    assert _discontinued(first) == timezone.localdate()
    assert _discontinued(first_minor) == timezone.localdate()
    assert is_major_unsupported(service, 1)


@pytest.mark.django_db
def test_ending_support_leaves_the_other_majors_supported():
    service = _uapi_service()
    _released(service, 1, 0, 0)
    newer = _released(service, 2, 0, 0)

    end_support(service, 1)

    assert _discontinued(newer) is None
    assert not is_major_unsupported(service, 2)


@pytest.mark.django_db
def test_major_with_only_a_draft_cannot_have_support_ended():
    service = _uapi_service()
    draft = create_draft(service)

    with pytest.raises(SupportEndRefused):
        end_support(service, draft.major)

    assert _discontinued(draft) is None


@pytest.mark.django_db
def test_major_with_no_version_cannot_have_support_ended():
    service = _uapi_service()
    _released(service, 1, 0, 0)

    with pytest.raises(SupportEndRefused):
        end_support(service, 2)


@pytest.mark.django_db
def test_ending_support_twice_is_refused_and_keeps_the_first_date():
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    end_support(service, 1)
    first_date = _discontinued(released)

    with pytest.raises(SupportEndRefused):
        end_support(service, 1)

    assert _discontinued(released) == first_date


@pytest.mark.django_db
def test_legacy_data_service_cannot_have_support_ended():
    legacy = _legacy_service()
    released = _released(legacy, 1, 0, 0)

    with pytest.raises(SupportEndRefused):
        end_support(legacy, 1)

    assert _discontinued(released) is None


@pytest.mark.django_db
def test_draft_of_an_unsupported_major_is_not_released_as_that_major():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = _draft_with_rows(dataset, released)
    Version.objects.filter(pk=released.pk).update(discontinued=timezone.localdate())

    problems = release_problems(draft, VersionNumber(1, 1, 0))

    assert [(problem.field, str(problem.message)) for problem in problems] == [("number", UNSUPPORTED % 1)]


@pytest.mark.django_db
def test_draft_of_an_unsupported_major_releases_nothing():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = _draft_with_rows(dataset, released)
    Version.objects.filter(pk=released.pk).update(discontinued=timezone.localdate())

    with pytest.raises(ReleaseBlocked):
        release_draft(draft, VersionNumber(1, 0, 1), RELEASE_DATE, None)

    draft.refresh_from_db()
    assert draft.draft is True


@pytest.mark.django_db
def test_draft_of_an_unsupported_major_can_be_released_as_a_new_major():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = _draft_with_rows(dataset, released)
    Version.objects.filter(pk=released.pk).update(discontinued=timezone.localdate())

    assert _messages(release_problems(draft, VersionNumber(2, 0, 0))) == []


@pytest.mark.django_db
def test_editor_ends_support_from_the_service_page(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    service = _uapi_service()
    released = _released(service, 1, 0, 0)

    resp = app.post(reverse("service-end-support", args=[service.pk, 1]))

    assert resp.status_code == 302
    assert _discontinued(released) == timezone.localdate()


@pytest.mark.django_db
def test_user_who_cannot_edit_the_service_cannot_end_support(app: DjangoTestApp):
    app.set_user(UserFactory())
    service = _uapi_service()
    released = _released(service, 1, 0, 0)

    resp = app.post(reverse("service-end-support", args=[service.pk, 1]), status=403)

    assert resp.status_code == 403
    assert _discontinued(released) is None


@pytest.mark.django_db
def test_end_support_is_post_only(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    service = _uapi_service()
    _released(service, 1, 0, 0)

    app.get(reverse("service-end-support", args=[service.pk, 1]), status=405)


@pytest.mark.django_db
def test_end_support_of_a_legacy_service_is_not_found(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    legacy = _legacy_service()
    _released(legacy, 1, 0, 0)

    app.post(reverse("service-end-support", args=[legacy.pk, 1]), status=404)


@pytest.mark.django_db
def test_service_page_offers_end_support_to_editors_only(app: DjangoTestApp):
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    url = reverse("dataset-detail", args=[service.pk]) + f"?resource_version={released.pk}"
    action = reverse("service-end-support", args=[service.pk, 1])

    app.set_user(UserFactory(is_staff=True))
    assert action in app.get(url).text

    app.set_user(UserFactory())
    assert action not in app.get(url).text


@pytest.mark.django_db
def test_form_shows_the_unsupported_major_reason(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = _draft_with_rows(dataset, released)
    Version.objects.filter(pk=released.pk).update(discontinued=timezone.localdate())

    form = app.get(reverse("version-create", args=[dataset.pk, draft.pk])).forms["version-form"]
    form["number"] = "1.1.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=14)
    resp = form.submit()

    assert [str(error) for error in resp.context["form"].errors["number"]] == [UNSUPPORTED % 1]
    draft.refresh_from_db()
    assert draft.draft is True


@pytest.mark.django_db
def test_service_page_shows_the_end_date_and_no_action_for_an_ended_major(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    service = _uapi_service()
    released = _released(service, 1, 0, 0)
    _released(service, 2, 0, 0)
    end_support(service, 1)
    url = reverse("dataset-detail", args=[service.pk]) + f"?resource_version={released.pk}"

    page = app.get(url).text

    assert reverse("service-end-support", args=[service.pk, 1]) not in page
    assert reverse("service-end-support", args=[service.pk, 2]) in page
    assert timezone.localdate().strftime("%Y") in page
