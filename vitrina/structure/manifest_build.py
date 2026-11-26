"""Build the Manifest of a version from its own rows, and store its structure errors (spec 6.5).

Dependencies and the base are added in task 19.
"""

from __future__ import annotations

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone

from vitrina.comments.models import Comment
from vitrina.structure import spinta as spinta_adapter
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import Manifest, Version
from vitrina.structure.services import _get_sys_user
from vitrina.structure.spinta import ManifestError


def build_manifest(version: Version) -> Manifest:
    """Store the `simple` document of `version`, and replace its structure errors with the new ones."""
    errors: list[ManifestError] = []
    doc = spinta_adapter.copy(render_manifest(version), "simple", on_error=lambda error, _raised: errors.append(error))
    errors = _merge_errors(errors, spinta_adapter.check(doc))
    with transaction.atomic():
        manifest, _ = Manifest.objects.update_or_create(
            version=version,
            defaults={
                "document": doc,
                "spinta_version": spinta_adapter.version(),
                "stale": False,
                "built_at": timezone.now(),
            },
        )
        _store_structure_errors(version, errors)
    return manifest


def _merge_errors(copied: list[ManifestError], checked: list[ManifestError]) -> list[ManifestError]:
    """`check` repeats the errors of `copy` on the same element, in strict form (an unresolved reference is a warning
    in `copy` and an error in `check`). So a copied error that `check` reports again is dropped."""
    reported = {_element_key(error) for error in checked}
    return [error for error in copied if _element_key(error) not in reported] + checked


def _element_key(error: ManifestError) -> tuple:
    return error["code"], error["index"], error["key"]


def _store_structure_errors(version: Version, errors: list[ManifestError]) -> None:
    ct = ContentType.objects.get_for_model(Version)
    Comment.objects.filter(content_type=ct, object_id=version.pk, type=Comment.STRUCTURE_ERROR).delete()
    sys_user = _get_sys_user()
    for error in errors:
        Comment.objects.create(
            user=sys_user,
            content_type=ct,
            object_id=version.pk,
            type=Comment.STRUCTURE_ERROR,
            body=error["message"],
        )
