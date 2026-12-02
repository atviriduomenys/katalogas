"""The post-processing job of a version: its states, cancellation, the status page and `rebuild_manifest` (spec 6.5)."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from tests.structure.test_manifest import _version
from tests.structure.helpers import expected_manifest
from vitrina.comments.models import Comment
from vitrina.structure import VersionStatus
from vitrina.structure.factories import ModelFactory, VersionFactory
from vitrina.structure import spinta as adapter
from vitrina.structure.manifest_build import build_manifest, run_manifest_job, start_manifest_job
from vitrina.structure.models import Manifest, ManifestState, Metadata, PropertyElement, Version, VersionElement
from vitrina.structure.services import edit_element

BASIC = ("models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description")


def _manifest(version) -> Manifest:
    return Manifest.objects.get(version=version)


def _structure_errors(version) -> list[str]:
    return list(
        Comment.objects.filter(object_id=version.pk, type=Comment.STRUCTURE_ERROR).values_list("body", flat=True)
    )


def _break_reference(version) -> None:
    """Sets the `ref` of the `ref` property `person` to a model that does not exist, in its element."""
    row = next(
        row
        for row in VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(PropertyElement), current_id__isnull=False
        )
        if row.current.name == "person" and row.current.type == "ref"
    )
    edit_element(version, row.uuid, {"ref": "Missing"})


@pytest.fixture
def broker():
    """The Celery enqueue and the revoke, without a broker."""
    with (
        patch("vitrina.structure.manifest_build.AsyncResult") as result,
        patch("vitrina.structure.tasks.build_manifest_task.apply_async") as apply,
    ):
        yield SimpleNamespace(result=result, apply=apply)


@pytest.fixture
def start(broker, django_capture_on_commit_callbacks):
    """Start a job and run the after-commit callbacks, as a commit does."""

    def _start(version):
        with django_capture_on_commit_callbacks(execute=True):
            return start_manifest_job(version)

    return _start


# States


@pytest.mark.django_db
def test_job__passes_resolving_then_checking_then_done():
    version = _version(*BASIC)
    job_id = start_manifest_job(version)
    seen = {}
    real_copy, real_check = adapter.copy, adapter.check

    def spy_copy(*args, **kwargs):
        seen["copy"] = _manifest(version).state
        return real_copy(*args, **kwargs)

    def spy_check(doc, **kwargs):
        manifest = _manifest(version)
        seen["check"] = (manifest.state, manifest.stale, manifest.document is not None)
        return real_check(doc, **kwargs)

    with patch.object(adapter, "copy", side_effect=spy_copy), patch.object(adapter, "check", side_effect=spy_check):
        run_manifest_job(version.pk, job_id)

    assert seen == {"copy": ManifestState.RESOLVING, "check": (ManifestState.CHECKING, False, True)}
    manifest = _manifest(version)
    assert manifest.state == ManifestState.DONE
    assert manifest.error is None
    assert manifest.stale is False
    assert manifest.document == expected_manifest(version)


@pytest.mark.django_db
def test_job__starts_queued_and_stale(start):
    version = _version(*BASIC)
    build_manifest(version)

    start(version)

    manifest = _manifest(version)
    assert manifest.state == ManifestState.QUEUED
    assert manifest.stale is True


@pytest.mark.django_db
def test_job__stamps_the_time_of_each_state(start):
    version = _version(*BASIC)
    job_id = start(version)
    queued_at = _manifest(version).state_at
    seen = {}
    real_check = adapter.check

    def spy_check(doc, **kwargs):
        seen["checking_at"] = _manifest(version).state_at
        return real_check(doc, **kwargs)

    with patch.object(adapter, "check", side_effect=spy_check):
        run_manifest_job(version.pk, job_id)

    assert queued_at is not None
    assert seen["checking_at"] > queued_at
    assert _manifest(version).state_at > seen["checking_at"]


@pytest.mark.django_db
def test_job__failure_stores_the_error_and_keeps_the_document_stale():
    version = _version(*BASIC)
    job_id = start_manifest_job(version)

    with patch.object(adapter, "copy", side_effect=RuntimeError("Spinta is down")):
        run_manifest_job(version.pk, job_id)

    manifest = _manifest(version)
    assert manifest.state == ManifestState.FAILED
    assert manifest.error == "Spinta is down"
    assert manifest.stale is True
    assert manifest.document is None
    assert _structure_errors(version) == []


@pytest.mark.django_db
def test_job__check_errors_do_not_fail_the_job():
    version = _version(*BASIC)
    _break_reference(version)
    job_id = start_manifest_job(version)

    run_manifest_job(version.pk, job_id)

    manifest = _manifest(version)
    assert manifest.state == ManifestState.DONE
    assert manifest.error is None
    assert len(_structure_errors(version)) == 1


@pytest.mark.django_db
def test_job__retry_after_failure_runs_again(start):
    version = _version(*BASIC)
    job_id = start_manifest_job(version)
    with patch.object(adapter, "copy", side_effect=RuntimeError("Spinta is down")):
        run_manifest_job(version.pk, job_id)

    start(version)
    run_manifest_job(version.pk, _manifest(version).task_id)

    manifest = _manifest(version)
    assert manifest.state == ManifestState.DONE
    assert manifest.error is None
    assert manifest.document is not None


# Cancellation


@pytest.mark.django_db
def test_start__revokes_the_running_job(broker, start):
    version = _version(*BASIC)
    first = start(version)

    second = start(version)

    broker.result.assert_called_once_with(first)
    broker.result.return_value.revoke.assert_called_once_with()
    assert [call.kwargs["task_id"] for call in broker.apply.call_args_list] == [first, second]
    assert [call.kwargs["args"] for call in broker.apply.call_args_list] == [[version.pk], [version.pk]]
    assert _manifest(version).task_id == second


@pytest.mark.django_db
def test_start__does_not_revoke_a_finished_job(broker, start):
    version = _version(*BASIC)
    first = start(version)
    run_manifest_job(version.pk, first)

    start(version)

    broker.result.assert_not_called()


@pytest.mark.django_db
def test_cancelled_job_is_not_run_and_writes_nothing():
    version = _version(*BASIC)
    _break_reference(version)
    first = start_manifest_job(version)
    second = start_manifest_job(version)

    run_manifest_job(version.pk, first)

    manifest = _manifest(version)
    assert manifest.task_id == second
    assert manifest.state == ManifestState.QUEUED
    assert manifest.document is None
    assert _structure_errors(version) == []


@pytest.mark.django_db
def test_job_superseded_during_the_check_writes_no_result():
    version = _version(*BASIC)
    _break_reference(version)
    first = start_manifest_job(version)
    real_check = adapter.check

    def change_during_check(doc, **kwargs):
        second = start_manifest_job(version)  # a data change while this job checks
        assert second != first
        return real_check(doc, **kwargs)

    with patch.object(adapter, "check", side_effect=change_during_check):
        run_manifest_job(version.pk, first)

    manifest = _manifest(version)
    assert manifest.task_id != first
    assert manifest.state == ManifestState.QUEUED
    assert manifest.stale is True
    assert _structure_errors(version) == []


# Data changes start the job, once per transaction


@pytest.mark.django_db
def test_change_of_a_draft_marks_stale_and_schedules_the_job():
    version = VersionFactory(status=VersionStatus.DRAFT)
    Manifest.objects.create(version=version, stale=False, state=ManifestState.DONE)

    with patch("vitrina.structure.signals.schedule_manifest_job") as schedule:
        ModelFactory(dataset=version.dataset, metadata_version=version)

    assert _manifest(version).stale is True
    schedule.assert_called_with(version.pk)


@pytest.mark.django_db(transaction=True)
def test_changes_in_one_commit_start_one_job(broker):
    version = VersionFactory(status=VersionStatus.DRAFT)
    Manifest.objects.update_or_create(version=version, defaults={"stale": False, "state": ManifestState.DONE})
    broker.apply.reset_mock()  # the factories above start a job too

    with transaction.atomic():
        ModelFactory(dataset=version.dataset, metadata_version=version)
        ModelFactory(dataset=version.dataset, metadata_version=version)

    assert broker.apply.call_count == 1


@pytest.mark.django_db
def test_change_of_a_released_version_does_not_start_a_job(django_capture_on_commit_callbacks):
    version = _version(*BASIC)
    build_manifest(version)
    before = _manifest(version)
    Version.objects.filter(pk=version.pk).update(status=VersionStatus.STABLE)
    meta = Metadata.objects.filter(metadata_version=version).order_by("pk").first()

    with django_capture_on_commit_callbacks(execute=True):
        meta.source = "changed after release"
        meta.save()

    manifest = _manifest(version)
    assert manifest.stale is False
    assert manifest.state == before.state
    assert manifest.task_id == before.task_id


@override_settings(CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=True)
@pytest.mark.django_db
def test_eager_job_builds_the_manifest_on_commit(django_capture_on_commit_callbacks):
    version = _version(*BASIC)

    with django_capture_on_commit_callbacks(execute=True):
        start_manifest_job(version)

    manifest = _manifest(version)
    assert manifest.state == ManifestState.DONE
    assert manifest.stale is False
    assert manifest.document == expected_manifest(version)


# Status page and retry


@pytest.mark.django_db
def test_status_page_redirects_to_next_when_done(app):
    version = _version(*BASIC)
    build_manifest(version)
    url = reverse("version-manifest-status", args=[version.dataset.pk, version.pk])

    response = app.get(url, {"next": "/somewhere/"})

    assert response.status_code == 302
    assert response.location.endswith("/somewhere/")


@pytest.mark.django_db
def test_status_page_polls_the_state_while_the_job_runs(app, start):
    version = _version(*BASIC)
    start(version)
    url = reverse("version-manifest-status", args=[version.dataset.pk, version.pk])

    response = app.get(url, {"next": "/somewhere/"})

    assert response.status_code == 200
    assert 'http-equiv="refresh"' not in response.text
    assert reverse("version-manifest-state", args=[version.dataset.pk, version.pk]) in response.text
    assert str(ManifestState.QUEUED.label) in response.text


@pytest.mark.django_db
def test_state_endpoint_reports_progress_and_time_in_state(app):
    version = _version(*BASIC)
    Manifest.objects.update_or_create(
        version=version,
        defaults={
            "state": ManifestState.CHECKING,
            "stale": True,
            "task_id": "job",
            "state_at": timezone.now() - timedelta(seconds=20),
        },
    )
    url = reverse("version-manifest-state", args=[version.dataset.pk, version.pk])

    data = app.get(url).json

    assert data["progress"] == 67
    assert 20 <= data["seconds_in_state"] <= 30
    assert data["waiting"] is False


@pytest.mark.django_db
def test_state_endpoint_warns_when_a_job_waits_in_the_queue(app):
    version = _version(*BASIC)
    Manifest.objects.update_or_create(
        version=version,
        defaults={
            "state": ManifestState.QUEUED,
            "stale": True,
            "task_id": "job",
            "state_at": timezone.now() - timedelta(minutes=5),
        },
    )
    url = reverse("version-manifest-state", args=[version.dataset.pk, version.pk])

    data = app.get(url).json

    assert data["progress"] == 0
    assert data["waiting"] is True


@pytest.mark.django_db
def test_state_endpoint_of_a_fresh_queued_job_is_not_waiting(app, start):
    version = _version(*BASIC)
    start(version)
    url = reverse("version-manifest-state", args=[version.dataset.pk, version.pk])

    assert app.get(url).json["waiting"] is False


@pytest.mark.django_db
def test_status_page_shows_the_progress_bar_and_the_queue_warning(app, start):
    version = _version(*BASIC)
    start(version)
    url = reverse("version-manifest-status", args=[version.dataset.pk, version.pk])

    response = app.get(url, {"next": "/somewhere/"})

    assert 'id="manifest-progress"' in response.text
    assert 'id="manifest-waiting"' in response.text


@pytest.mark.django_db
def test_state_endpoint_reports_a_running_job_as_not_ready(app, start):
    version = _version(*BASIC)
    start(version)
    url = reverse("version-manifest-state", args=[version.dataset.pk, version.pk])

    data = app.get(url, {"next": "/somewhere/"}).json

    assert data["state"] == ManifestState.QUEUED
    assert data["state_label"] == str(ManifestState.QUEUED.label)
    assert data["ready"] is False
    assert data["is_failed"] is False
    assert data["next_url"] == "/somewhere/"


@pytest.mark.django_db
def test_state_endpoint_reports_a_done_job_as_ready(app):
    version = _version(*BASIC)
    build_manifest(version)
    url = reverse("version-manifest-state", args=[version.dataset.pk, version.pk])

    data = app.get(url, {"next": "/somewhere/"}).json

    assert data["ready"] is True
    assert data["next_url"] == "/somewhere/"


@pytest.mark.django_db
def test_state_endpoint_reports_a_failed_job_with_its_error(app):
    version = _version(*BASIC)
    Manifest.objects.update_or_create(
        version=version, defaults={"state": ManifestState.FAILED, "error": "Spinta is down", "stale": True}
    )
    url = reverse("version-manifest-state", args=[version.dataset.pk, version.pk])

    data = app.get(url).json

    assert data["is_failed"] is True
    assert data["error"] == "Spinta is down"
    assert data["ready"] is False


@pytest.mark.django_db
def test_state_endpoint_of_a_stale_done_manifest_starts_the_job(app):
    version = _version(*BASIC)
    build_manifest(version)
    Manifest.objects.filter(version=version).update(stale=True)
    url = reverse("version-manifest-state", args=[version.dataset.pk, version.pk])

    data = app.get(url).json

    assert _manifest(version).state == ManifestState.QUEUED
    assert data["ready"] is False


@pytest.mark.django_db
def test_state_endpoint_ignores_a_next_url_to_another_host(app):
    version = _version(*BASIC)
    build_manifest(version)
    url = reverse("version-manifest-state", args=[version.dataset.pk, version.pk])

    data = app.get(url, {"next": "https://evil.example/"}).json

    assert "evil.example" not in data["next_url"]


@pytest.mark.django_db
def test_status_page_without_manifest_starts_the_job(app):
    version = _version(*BASIC)
    Manifest.objects.filter(version=version).delete()
    url = reverse("version-manifest-status", args=[version.dataset.pk, version.pk])

    response = app.get(url)

    assert response.status_code == 200
    assert _manifest(version).state == ManifestState.QUEUED


@pytest.mark.django_db
def test_status_page_of_a_stale_done_manifest_starts_the_job(app):
    version = _version(*BASIC)
    build_manifest(version)
    Manifest.objects.filter(version=version).update(stale=True)
    url = reverse("version-manifest-status", args=[version.dataset.pk, version.pk])

    response = app.get(url, {"next": "/somewhere/"})

    assert response.status_code == 200
    assert _manifest(version).state == ManifestState.QUEUED


@pytest.mark.django_db
def test_status_page_shows_the_error_and_a_retry_button_when_failed(app):
    version = _version(*BASIC)
    Manifest.objects.update_or_create(
        version=version, defaults={"state": ManifestState.FAILED, "error": "Spinta is down", "stale": True}
    )
    url = reverse("version-manifest-status", args=[version.dataset.pk, version.pk])

    response = app.get(url, {"next": "/somewhere/"})

    assert response.status_code == 200
    assert "Spinta is down" in response.text
    assert 'http-equiv="refresh"' not in response.text
    assert reverse("version-manifest-retry", args=[version.dataset.pk, version.pk]) in response.text


@pytest.mark.django_db
def test_status_page_does_not_restart_a_failed_job(app):
    version = _version(*BASIC)
    Manifest.objects.update_or_create(version=version, defaults={"state": ManifestState.FAILED, "error": "boom"})
    url = reverse("version-manifest-status", args=[version.dataset.pk, version.pk])

    app.get(url)

    assert _manifest(version).state == ManifestState.FAILED


@pytest.mark.django_db
def test_status_page_ignores_a_next_url_to_another_host(app):
    version = _version(*BASIC)
    build_manifest(version)
    url = reverse("version-manifest-status", args=[version.dataset.pk, version.pk])

    response = app.get(url, {"next": "https://evil.example/"})

    assert response.status_code == 302
    assert "evil.example" not in response.location


@pytest.mark.django_db
def test_retry_starts_a_new_job_and_keeps_next(app):
    version = _version(*BASIC)
    Manifest.objects.update_or_create(version=version, defaults={"state": ManifestState.FAILED, "error": "boom"})
    url = reverse("version-manifest-retry", args=[version.dataset.pk, version.pk])

    response = app.post(f"{url}?next=/somewhere/")

    manifest = _manifest(version)
    assert manifest.state == ManifestState.QUEUED
    assert manifest.error is None
    assert response.status_code == 302
    assert response.location.endswith(
        reverse("version-manifest-status", args=[version.dataset.pk, version.pk]) + "?next=%2Fsomewhere%2F"
    )


# rebuild_manifest


@pytest.mark.django_db
def test_rebuild_manifest__recomputes_the_document_from_the_rows():
    version = _version(*BASIC)
    build_manifest(version)
    Manifest.objects.filter(version=version).update(document={"model": {}}, spinta_version="0.0.0-old")

    call_command("rebuild_manifest")

    manifest = _manifest(version)
    assert manifest.document == expected_manifest(version)
    assert manifest.document["model"]["datasets/gov/golden/basic/Person"]["implied"] is not None
    assert manifest.spinta_version == adapter.version()
    assert manifest.stale is False


@pytest.mark.django_db
def test_rebuild_manifest__skips_a_manifest_of_the_running_spinta():
    version = _version(*BASIC)
    build_manifest(version)
    Manifest.objects.filter(version=version).update(document={"model": {}})

    call_command("rebuild_manifest")

    assert _manifest(version).document == {"model": {}}


@pytest.mark.django_db
def test_rebuild_manifest__one_version_id_rebuilds_only_that_version():
    version = _version(*BASIC)
    build_manifest(version)
    Manifest.objects.filter(version=version).update(document={"model": {}}, spinta_version="0.0.0-old")

    call_command("rebuild_manifest", str(version.pk + 1000))
    assert _manifest(version).document == {"model": {}}

    call_command("rebuild_manifest", str(version.pk))
    assert _manifest(version).document == expected_manifest(version)


@pytest.mark.django_db
def test_rebuild_manifest__skips_a_version_with_a_running_job(start):
    version = _version(*BASIC)
    build_manifest(version)
    start(version)
    Manifest.objects.filter(version=version).update(document={"model": {}}, spinta_version="0.0.0-old")

    call_command("rebuild_manifest")

    assert _manifest(version).document == {"model": {}}
