"""`build_manifest`: the Manifest of a version from its own rows, and its structure errors (spec 6.5)."""

from __future__ import annotations

import pytest
from django.contrib.contenttypes.models import ContentType

from tests.structure.test_manifest import _version
from tests.structure.helpers import expected_manifest
from vitrina.comments.models import Comment
from vitrina.structure import spinta as adapter
from vitrina.structure.manifest_build import ManifestNotExportable, build_manifest, structure_csv
from vitrina.structure.models import Manifest, PropertyElement, VersionElement
from vitrina.structure.services import edit_element

BASIC = ("models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description")


def _structure_errors(version) -> list[str]:
    return list(
        Comment.objects.filter(object_id=version.pk, type=Comment.STRUCTURE_ERROR).values_list("body", flat=True)
    )


def _set_reference(version, ref: str) -> None:
    """Sets the `ref` of the `ref` property `person` in the element the manifest reads (spec 6.2)."""
    row = next(
        row
        for row in VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(PropertyElement), current_id__isnull=False
        )
        if row.current.name == "person" and row.current.type == "ref"
    )
    edit_element(version, row.uuid, {"ref": ref})


def _break_reference(version) -> None:
    """A `ref` property that points to a model which does not exist (a structure error, not an import error)."""
    _set_reference(version, "Missing")


def _fix_reference(version) -> None:
    _set_reference(version, "Person")


@pytest.mark.django_db
def test_build_manifest__stores_the_document_of_the_own_rows():
    version = _version(*BASIC)

    manifest = build_manifest(version)

    assert manifest.version == version
    assert manifest.document == expected_manifest(version)
    assert manifest.spinta_version == adapter.version()
    assert manifest.built_at is not None
    assert manifest.stale is False
    assert manifest.document["model"]["datasets/gov/golden/basic/Person"]["implied"] is not None
    assert Manifest.objects.get(version=version).document == manifest.document


@pytest.mark.django_db
def test_build_manifest__clears_stale_on_rebuild():
    version = _version(*BASIC)
    build_manifest(version)
    Manifest.objects.filter(version=version).update(stale=True)

    build_manifest(version)

    assert Manifest.objects.get(version=version).stale is False
    assert Manifest.objects.filter(version=version).count() == 1


@pytest.mark.django_db
def test_build_manifest__clean_version_has_no_structure_errors():
    version = _version(*BASIC)

    build_manifest(version)

    assert _structure_errors(version) == []


@pytest.mark.django_db
def test_build_manifest__error_becomes_one_structure_error_comment():
    version = _version(*BASIC)
    _break_reference(version)

    build_manifest(version)

    comments = Comment.objects.filter(object_id=version.pk, type=Comment.STRUCTURE_ERROR)
    assert len(comments) == 1
    assert "Missing" in comments[0].body
    assert comments[0].content_object == version


@pytest.mark.django_db
def test_build_manifest__error_seen_by_copy_and_check_is_stored_once():
    version = _version(*BASIC)
    row = next(
        row
        for row in VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(PropertyElement), current_id__isnull=False
        ).order_by("index")
        if row.current.name == "id" and row.current.type == "integer"
    )
    edit_element(version, row.uuid, {"type": "integr"})

    build_manifest(version)

    assert len(_structure_errors(version)) == 1


@pytest.mark.django_db
def test_build_manifest__rebuild_replaces_the_structure_errors():
    version = _version(*BASIC)
    _break_reference(version)
    build_manifest(version)

    build_manifest(version)

    assert len(_structure_errors(version)) == 1


@pytest.mark.django_db
def test_build_manifest__rebuild_after_fix_removes_the_structure_errors():
    version = _version(*BASIC)
    _break_reference(version)
    build_manifest(version)
    _fix_reference(version)

    build_manifest(version)

    assert _structure_errors(version) == []


@pytest.mark.django_db
def test_structure_csv__keeps_the_output_when_the_manifest_has_errors():
    version = _version(*BASIC)
    _break_reference(version)
    build_manifest(version)

    assert structure_csv(version).startswith(b"id,dataset,")


@pytest.mark.django_db
def test_structure_csv__raises_when_spinta_cannot_write_an_element():
    version = _version(*BASIC)
    build_manifest(version)
    doc = Manifest.objects.get(version=version).document
    next(iter(doc["property"].values()))["given"]["type"] = "nosuchtype"
    Manifest.objects.filter(version=version).update(document=doc)

    with pytest.raises(ManifestNotExportable):
        structure_csv(version)
