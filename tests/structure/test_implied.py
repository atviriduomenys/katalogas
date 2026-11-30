"""`VersionElement.implied`: the write-back of the implied values, their diff, and the copy (spec 6.2, 6.3, 6.5, 6.7).

`Prefix` stands in for an element table, as in test_element_writers.py, until tasks 26-35 create the children. The own
rows of a built document are stand-ins too, one per element with an index, so the write-back can find them.
"""

from __future__ import annotations

import datetime
from io import StringIO

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from tests.structure.test_manifest import _version
from tests.structure.test_manifest_dependencies import (
    A_CSV,
    CHILD_CSV,
    GROUP,
    IS_CSV,
    _dataset,
    _import,
    _pin,
)
from tests.structure.helpers import as_lt
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.structure import ChangeKind, VersionStatus
from vitrina.structure.changes import diff, kind_of
from vitrina.structure.factories import VersionFactory
from vitrina.structure.manifest import render_manifest
from vitrina.structure.manifest_build import build_manifest, run_manifest_job
from vitrina.structure.models import (
    DatasetHeader,
    DistributionElement,
    EnumElement,
    EnumItemElement,
    Manifest,
    ManifestState,
    ModelElement,
    Prefix,
    PrefixElement,
    PropertyElement,
    Version,
    VersionElement,
)
from vitrina.structure.release_checks import release_problems
from vitrina.structure.semver import VersionNumber
from vitrina.structure.services import (
    _share_elements,
    create_draft,
    delete_element,
    element_models,
    pin_base,
    record_implied,
    release_draft,
)

BASIC = ("models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description")
RELEASE_DATE = timezone.make_aware(datetime.datetime.combine(datetime.date(2099, 1, 15), datetime.time.min))


def _ct() -> ContentType:
    return ContentType.objects.get_for_model(Prefix)


def _own_rows(version: Version, document: dict, kind: str | None = None) -> None:
    """One stand-in row per own element of `document`, keyed by its path, with the element's index (spec 6.2)."""
    for type_, elements in _elements(document):
        if type_ == "prefix":
            # The prefix rows are real rows since task 32, not stand-ins.
            continue
        for path, element in elements.items():
            if element.get("index") is None:
                continue
            prefix = Prefix.objects.create(name=f"{type_}/{path}", uri="")
            VersionElement.objects.create(
                version=version,
                element_type=_ct(),
                uuid=f"{type_}/{path}",
                current_id=prefix.pk,
                kind=kind,
                origin=version,
                index=element["index"],
            )


def _elements(document: dict):
    """The element types of a document, without the `spinta` and `manifest` keys."""
    for type_, elements in document.items():
        if type_ not in ("spinta", "manifest"):
            yield type_, elements


def _row(version: Version, type_: str, path: str) -> VersionElement:
    return VersionElement.objects.get(version=version, uuid=f"{type_}/{path}")


def _built_rows(version: Version, kind: str | None = None) -> Version:
    """Stand-in rows for the own elements of `version`, then its Manifest. The write-back fills `implied`."""
    _own_rows(version, as_lt(render_manifest(version)), kind=kind)
    build_manifest(version)
    return version


def _release(version: Version, major: int) -> Version:
    """Release a draft with stand-in rows as 1.0.0, 2.0.0 ... (kind MINOR for a root draft, spec 6.7)."""
    return release_draft(version, VersionNumber(major, 0, 0), RELEASE_DATE, None)


# Pure diff (spec 6.2, 6.7)


def test_implied_value_that_differs_from_the_parent_is_in_change_as_implied_field():
    change = diff({"title": "A"}, {"title": "A"}, {"visibility": "private"}, {"visibility": "public"})

    assert change == {"implied.visibility": {"old": "private", "new": "public"}}


def test_implied_uri_change_is_major():
    change = diff({}, {}, {"uri": "http://a/"}, {"uri": "http://b/"})

    assert kind_of(change) == ChangeKind.MAJOR


def test_implied_visibility_change_is_patch():
    change = diff({}, {}, {"visibility": "private"}, {"visibility": "public"})

    assert kind_of(change) == ChangeKind.PATCH


def test_implied_level_and_prepare_ast_changes_are_in_change():
    change = diff({}, {}, {"level": 1, "prepare_ast": ["a"]}, {"level": 3, "prepare_ast": ["b"]})

    assert set(change) == {"implied.level", "implied.prepare_ast"}
    assert kind_of(change) == ChangeKind.PATCH


def test_implied_field_in_the_table_has_its_kind():
    change = diff({}, {}, {"type": "string"}, {"type": "integer"})

    assert kind_of(change) == ChangeKind.MAJOR


def test_no_parent_implied_means_no_implied_change():
    """A parent row that was never written back has no implied values to compare with (spec 6.2)."""
    assert diff({"title": "A"}, {"title": "A"}, None, {"visibility": "public"}) is None


def test_null_title_is_no_change_and_a_language_added_is_a_change():
    assert diff({"title": None}, {"title": ""}) is None
    assert diff({}, {}, {"title": None}, {"title": {}}) is None

    change = diff({}, {}, {"title": {"lt": "Miestas"}}, {"title": {"lt": "Miestas", "en": "Town"}})

    assert change == {"implied.title": {"old": {"lt": "Miestas"}, "new": {"lt": "Miestas", "en": "Town"}}}
    assert kind_of(change) == ChangeKind.PATCH


def test_language_added_to_a_given_title_is_a_title_change():
    change = diff({"title": {"lt": "Miestas"}}, {"title": {"lt": "Miestas", "en": "Town"}})

    assert change == {"title": {"old": {"lt": "Miestas"}, "new": {"lt": "Miestas", "en": "Town"}}}
    assert kind_of(change) == ChangeKind.PATCH


def test_language_removed_or_changed_is_a_title_change():
    assert diff({}, {}, {"description": {"lt": "a", "en": "b"}}, {"description": {"lt": "a"}}) is not None
    assert diff({}, {}, {"title": {"lt": "a"}}, {"title": {"lt": "b"}}) is not None


# Element tables and the column (spec 6.2)


def test_no_concrete_element_model_has_an_implied_field():
    for model in element_models():
        assert "implied" not in {field.name for field in model._meta.get_fields()}, model


def test_version_element_implied_is_a_nullable_jsonfield():
    field = VersionElement._meta.get_field("implied")

    assert field.null is True
    assert field.get_internal_type() == "JSONField"


# Write-back (spec 6.5)


@pytest.mark.django_db
def test_build_writes_each_own_rows_implied_from_the_document():
    version = _built_rows(_version(*BASIC))

    doc = Manifest.objects.get(version=version).document
    for type_, elements in _elements(doc):
        if type_ == "prefix":
            # The prefix rows are real rows since task 32, so they have no stand-in with this uuid.
            continue
        for path, element in elements.items():
            if element.get("index") is None:
                continue
            assert _row(version, type_, path).implied == (element.get("implied") or {})


@pytest.mark.django_db
def test_deleted_row_has_null_implied_and_a_dependency_has_no_row():
    version = _version(*BASIC)
    _own_rows(version, as_lt(render_manifest(version)))
    # The header, prefix, model, property, enum and resource rows are real (tasks 26-29, 32, 34); the other own rows
    # are stand-ins.
    real = [
        ContentType.objects.get_for_model(DatasetHeader),
        ContentType.objects.get_for_model(PrefixElement),
        ContentType.objects.get_for_model(ModelElement),
        ContentType.objects.get_for_model(PropertyElement),
        ContentType.objects.get_for_model(EnumElement),
        ContentType.objects.get_for_model(EnumItemElement),
        ContentType.objects.get_for_model(DistributionElement),
    ]
    deleted = VersionElement.objects.filter(version=version).exclude(element_type__in=real).order_by("index").first()
    VersionElement.objects.filter(pk=deleted.pk).update(current_id=None, index=None)

    build_manifest(version)

    assert VersionElement.objects.get(pk=deleted.pk).implied is None
    assert VersionElement.objects.filter(version=version).exclude(element_type__in=real).count() == len(
        _own_element_paths(version)
    )


def _own_element_paths(version: Version) -> list[str]:
    """The paths of the own rows that are stand-ins: the prefixes are real rows (task 32)."""
    doc = Manifest.objects.get(version=version).document
    return [
        path
        for type_, elements in _elements(doc)
        if type_ != "prefix"
        for path, element in elements.items()
        if element.get("index")
    ]


@pytest.mark.django_db
def test_write_back_writes_only_the_rows_whose_value_differs():
    version = _built_rows(_version(*BASIC))

    with CaptureQueriesContext(connection) as queries:
        build_manifest(version)

    updates = [
        query["sql"]
        for query in queries.captured_queries
        if query["sql"].startswith("UPDATE") and "version_element" in query["sql"]
    ]
    assert updates == []


@pytest.mark.django_db
def test_release_writes_implied_to_the_released_rows():
    version = _built_rows(_version(*BASIC), kind=ChangeKind.MINOR)

    _release(version, 1)

    # An enum list is not a row of the document, so it has no implied values (spec 6.2).
    rows = VersionElement.objects.filter(version=version, current_id__isnull=False, implied__isnull=True)
    assert not rows.exclude(element_type=ContentType.objects.get_for_model(EnumElement)).exists()


@pytest.mark.django_db
def test_rebuild_manifest_rewrites_implied_after_a_spinta_version_change():
    version = _built_rows(_version(*BASIC))
    VersionElement.objects.filter(version=version).update(implied={"stale": True})
    Manifest.objects.filter(version=version).update(spinta_version="0.0.0")

    call_command("rebuild_manifest", stdout=StringIO())

    assert not VersionElement.objects.filter(version=version, implied={"stale": True}).exists()
    assert VersionElement.objects.filter(version=version, implied__isnull=False).exists()


# Copy and deletion (spec 6.3, 5.2)


@pytest.mark.django_db
def test_new_draft_copies_the_implied_of_the_parent_rows():
    parent = _built_rows(_version(*BASIC), kind=ChangeKind.MINOR)
    _release(parent, 1)
    parent_rows = {row.uuid: row.implied for row in VersionElement.objects.filter(version=parent)}

    draft = create_draft(parent.dataset, parent)

    copied = {row.uuid: row.implied for row in VersionElement.objects.filter(version=draft)}
    assert copied == parent_rows
    assert any(value for value in copied.values())


@pytest.mark.django_db
def test_deleted_row_is_not_copied_to_a_new_draft():
    dataset = DatasetFactory()
    parent = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    kept = Prefix.objects.create(name="kept", uri="")
    gone = Prefix.objects.create(name="gone", uri="")
    VersionElement.objects.create(
        version=parent,
        element_type=_ct(),
        uuid="kept",
        current_id=kept.pk,
        kind=ChangeKind.MINOR,
        origin=parent,
        index=0,
        implied={"visibility": "public"},
    )
    VersionElement.objects.create(
        version=parent,
        element_type=_ct(),
        uuid="gone",
        previous_id=gone.pk,
        kind=ChangeKind.MAJOR,
        origin=parent,
    )
    draft = VersionFactory(
        dataset=dataset, parent=parent, draft=True, status=VersionStatus.DRAFT, major=1, minor=0, patch=0
    )

    _share_elements(parent, draft)

    assert list(VersionElement.objects.filter(version=draft).values_list("uuid", "implied")) == [
        ("kept", {"visibility": "public"})
    ]


@pytest.mark.django_db
def test_deleting_an_element_sets_its_implied_to_null():
    parent = VersionFactory(
        dataset=DatasetFactory(), draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0
    )
    element = Prefix.objects.create(name="a", uri="")
    VersionElement.objects.create(
        version=parent,
        element_type=_ct(),
        uuid="a",
        current_id=element.pk,
        kind=ChangeKind.MINOR,
        origin=parent,
        index=0,
        implied={"visibility": "public"},
    )
    draft = create_draft(parent.dataset, parent)

    delete_element(draft, "a")

    assert VersionElement.objects.get(version=draft, uuid="a").implied is None
    assert VersionElement.objects.get(version=parent, uuid="a").implied == {"visibility": "public"}


# Two versions that share a variation (spec 6.2)


@pytest.mark.django_db
def test_base_change_alone_gives_the_implied_change_on_the_draft_row():
    """A changed implied value with no given change: the draft's row gets `change` and `kind` PATCH (spec 6.5, 6.7).

    The implied values come from the write-back, given explicitly, so the test does not depend on how Spinta inherits.
    """
    version = _built_rows(_version(*BASIC))
    index = _row(version, "model", "datasets/gov/golden/basic/Person").index
    version = _freeze(version)
    parent_implied = _row(version, "model", "datasets/gov/golden/basic/Person").implied
    draft = create_draft(version.dataset, version)
    record_implied(draft, {index: {**parent_implied, "visibility": "private"}})

    row = _row(draft, "model", "datasets/gov/golden/basic/Person")
    old = parent_implied.get("visibility")
    assert row.change == {"implied.visibility": {"old": old, "new": "private"}}
    assert row.kind == ChangeKind.PATCH
    assert row.origin_id == version.pk


@pytest.mark.django_db
def test_two_versions_that_share_a_variation_keep_their_own_implied():
    version = _built_rows(_version(*BASIC))
    index = _row(version, "model", "datasets/gov/golden/basic/Person").index
    version = _freeze(version)
    draft = create_draft(version.dataset, version)
    shared = _row(version, "model", "datasets/gov/golden/basic/Person")
    parent_implied = {**shared.implied, "visibility": "public"}
    record_implied(version, {index: parent_implied})
    record_implied(draft, {index: {**parent_implied, "visibility": "private"}})

    assert _row(draft, "model", "datasets/gov/golden/basic/Person").current_id == shared.current_id
    assert _row(version, "model", "datasets/gov/golden/basic/Person").implied["visibility"] == "public"
    assert _row(draft, "model", "datasets/gov/golden/basic/Person").implied["visibility"] == "private"


@pytest.mark.xfail(
    strict=True,
    reason="Spinta: a second copy of a linked document drops the base's inherited values (the base element keeps only "
    "its ref). `_copy` makes that second copy, so an inherited visibility is None. Strict: remove the mark when fixed.",
)
@pytest.mark.django_db
def test_base_change_through_the_build_gives_the_patch():
    """The base's visibility changes from public to private, the model has no given visibility (spec 5.8, 6.7)."""
    _, is_v1, child_v1, child_dataset, is_dataset = _based_child()
    _built_rows(child_v1, kind=ChangeKind.MINOR)
    is_v1, child_v1 = _freeze(is_v1), _freeze(child_v1)
    is_v2 = create_draft(is_dataset, is_v1)
    _import(is_dataset, _replace(IS_CSV, "Country", "public", "private"), version=is_v2)
    child_v2 = create_draft(child_dataset, child_v1)
    _import(child_dataset, _child_csv(), version=child_v2)
    pin_base(child_v2, is_v2)

    _run_job(child_v2)

    row = _row(child_v2, "model", f"{GROUP}child/Country")
    assert row.change == {"implied.visibility": {"old": "public", "new": "private"}}
    assert row.kind == ChangeKind.PATCH


# Release gate (spec 6.5, 6.7)


@pytest.mark.django_db
def test_release_is_blocked_while_state_is_not_done_even_when_not_stale():
    version = _built_rows(_version(*BASIC), kind=ChangeKind.MINOR)
    Manifest.objects.filter(version=version).update(stale=False, state=ManifestState.CHECKING)

    problems = release_problems(version, VersionNumber(1, 0, 0))

    assert any("Manifest" in str(problem.message) for problem in problems)


# Helpers for the base scenario


def _replace(csv: str, model: str, old: str, new: str) -> str:
    """The CSV with the visibility cell of the row of `model` replaced (column 14, spec 6.2)."""
    lines = []
    for line in csv.splitlines(keepends=True):
        cells = line.rstrip("\n").split(",")
        if len(cells) > 13 and cells[4] == model and cells[13] == old:
            cells[13] = new
            line = ",".join(cells) + "\n"
        lines.append(line)
    return "".join(lines)


def _child_csv() -> str:
    """The child with its Country only, whose visibility is not given. Town and Secret would fail without a match."""
    header_to_country = "".join(CHILD_CSV.splitlines(keepends=True)[:5])
    return _replace(header_to_country, "Country", "public", "")


def _based_child():
    a = _import(_dataset(f"{GROUP}a"), A_CSV)
    is_dataset = _dataset(f"{GROUP}is", subclass=DCATResourceSubclass.INFORMATION_SYSTEM)
    is_v1 = _import(is_dataset, IS_CSV)
    _pin(is_v1, a)
    child_dataset = _dataset(f"{GROUP}child", parent=is_dataset)
    child_v1 = _import(child_dataset, _child_csv())
    pin_base(child_v1, is_v1)
    is_dataset = Dataset.objects.get(pk=is_dataset.pk)
    return a, is_v1, child_v1, child_dataset, is_dataset


def _freeze(version: Version) -> Version:
    """Marks a draft as released, without its release checks. The dependency of the scenario's base changes its element
    names when released (`datasets/gov/dep/a/1/Region`), so the release check of the base would block it."""
    Version.objects.filter(pk=version.pk).update(
        draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0, released=RELEASE_DATE
    )
    return Version.objects.get(pk=version.pk)


def _run_job(version: Version) -> None:
    job_id = "job-10-1"
    Manifest.objects.update_or_create(
        version=version, defaults={"task_id": job_id, "state": ManifestState.QUEUED, "stale": True}
    )
    run_manifest_job(version.pk, job_id)
    assert Manifest.objects.get(version=version).state == ManifestState.DONE
