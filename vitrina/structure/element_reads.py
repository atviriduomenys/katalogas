"""The reads that the structure pages share: a version's element row, its child and its implied values (spec 5.9, 6.2).

The structure views and forms read here, and not `Metadata` or the legacy tables. The access and visibility values of an
element are strings (`"public"`), and the forms and views compare them on the `Metadata` scale (ints), so they are mapped here.
"""

from __future__ import annotations

from django.contrib.contenttypes.models import ContentType
from django.db import models

from vitrina.structure.models import Metadata, Version, VersionElement

ACCESS_LEVELS = {
    "private": Metadata.PRIVATE,
    "protected": Metadata.PROTECTED,
    "public": Metadata.PUBLIC,
    "open": Metadata.OPEN,
}
VISIBILITY_LEVELS = {
    "private": Metadata.PRIVATE,
    "protected": Metadata.PROTECTED,
    "package": Metadata.PACKAGE,
    "public": Metadata.VISIBILITY_PUBLIC,
}


def access_level(value: str | None) -> int | None:
    """The `Metadata` scale of an element `access` value, None when there is none."""
    return ACCESS_LEVELS.get(value or "")


def visibility_level(value: str | None) -> int | None:
    """The `Metadata` scale of an element `visibility` value, None when there is none."""
    return VISIBILITY_LEVELS.get(value or "")


def element_of(version: Version, uuid: str) -> VersionElement | None:
    """The row of `uuid` if it is an element of `version`."""
    return VersionElement.objects.filter(version=version, uuid=uuid, current_id__isnull=False).first()


def element_child(version: Version, model: type[models.Model], uuid: str) -> models.Model | None:
    """The element of the child table `model` for `uuid` in `version`, None when the element is another kind or absent."""
    row = element_of(version, uuid)
    if row is None or row.element_type_id != ContentType.objects.get_for_model(model).pk:
        return None
    return model.objects.filter(pk=row.current_id).first()


def implied_of(version: Version, uuid: str) -> dict:
    """The implied values of `uuid` in `version` (spec 5.9): empty when the element or its values are absent."""
    row = element_of(version, uuid)
    return dict(row.implied or {}) if row else {}
