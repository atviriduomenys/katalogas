"""The reads that the structure pages share: a version's element row, its child and its implied values (spec 5.9, 6.2).

The structure views and forms read here, and not `Metadata` or the legacy tables. The access and visibility values of an
element are strings (`"public"`), and the forms and views compare them on the `Metadata` scale (ints), so they are mapped here.
"""

from __future__ import annotations

from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import Q

from vitrina.structure.models import (
    BaseElement,
    DatasetHeader,
    DistributionElement,
    EnumElement,
    EnumItemElement,
    ModelElement,
    ModelScopeElement,
    ParamElement,
    ParamItemElement,
    PrefixElement,
    PropertyElement,
    Version,
    VersionElement,
)

# The scales of the `Metadata` values the forms compare (spec 4.0). Plain values, so the reads need no `Metadata` row.
ACCESS_PUBLIC = 2
VISIBILITY_PRIVATE = 0
VISIBILITY_PROTECTED = 1
VISIBILITY_PACKAGE = 2
VISIBILITY_PUBLIC = 3
ACCESS_LEVELS = {"private": 0, "protected": 1, "public": ACCESS_PUBLIC, "open": 3}
VISIBILITY_LEVELS = {
    "private": VISIBILITY_PRIVATE,
    "protected": VISIBILITY_PROTECTED,
    "package": VISIBILITY_PACKAGE,
    "public": VISIBILITY_PUBLIC,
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


def _by_copies(version: Version, model: type[models.Model], name: str, parent_uuid: str | None = None):
    """The current row of `model` in `version` whose copies (`VersionElement.name`, `parent_uuid`) match (spec 6.2).

    The name constraints (migration 0053) are on the copies, so the lookup reads them, and not the element rows.
    """
    rows = VersionElement.objects.filter(
        version=version,
        element_type=ContentType.objects.get_for_model(model),
        current_id__isnull=False,
        name=name,
    )
    if parent_uuid is not None:
        rows = rows.filter(parent_uuid=parent_uuid)
    row = rows.first()
    return model.objects.filter(pk=row.current_id).first() if row else None


def _current(version: Version, model: type[models.Model]) -> models.QuerySet:
    """The rows of `model` that are current in `version`. Looked up through `VersionElement.current_id` (spec 6.2)."""
    ids = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(model), current_id__isnull=False
    ).values("current_id")
    return model.objects.filter(pk__in=ids)


def model_element(version: Version, name: str) -> ModelElement | None:
    """The model of `version` with the URL key `name`: its short name, the last segment of the element name (as the URLs
    give it). A full name matches too.
    """
    if not name:
        return None
    return _current(version, ModelElement).filter(Q(name=name) | Q(name__endswith=f"/{name}")).first()


def property_element(version: Version, model_uuid: str, name: str) -> PropertyElement | None:
    """The property of the model `model_uuid` with that name."""
    return _current(version, PropertyElement).filter(model_uuid=model_uuid, name=name).first()


def enum_element(version: Version, name: str) -> EnumElement | None:
    """The named enum list of the dataset of `version` (spec 6.9): its uuid is `enum_uuid(header uuid, name)`."""
    from vitrina.structure.services import enum_uuid  # services imports this module

    header = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    ).first()
    if header is None or not name:
        return None
    return element_child(version, EnumElement, enum_uuid(header.uuid, name))


def enum_item_element(version: Version, list_uuid: str, item_uuid: str) -> EnumItemElement | None:
    """The item `item_uuid` of the list `list_uuid`. An inline item has no name, so its uuid is its key (spec 6.9)."""
    item = element_child(version, EnumItemElement, item_uuid)
    return item if item is not None and item.enum_uuid == list_uuid else None


def scope_element(version: Version, model_uuid: str, name: str) -> ModelScopeElement | None:
    """The scope of the model `model_uuid` with that name (its `ref`, spec 6.9). Looked up by the copies (spec 6.2)."""
    return _by_copies(version, ModelScopeElement, name, parent_uuid=model_uuid)


def param_element(version: Version, owner_uuid: str, name: str) -> ParamElement | None:
    """The param of the owner `owner_uuid` (the dataset header, a model or a resource) with that name."""
    return _current(version, ParamElement).filter(owner_uuid=owner_uuid, name=name).first()


def distribution_element(version: Version, name: str) -> DistributionElement | None:
    """The resource (distribution) of `version` with that name, unique within a version (spec 6.2)."""
    return _by_copies(version, DistributionElement, name)


def enum_items(version: Version, list_uuid: str) -> models.QuerySet:
    """The current items of the list `list_uuid` in `version`."""
    return _current(version, EnumItemElement).filter(enum_uuid=list_uuid)


def header_element(version: Version) -> DatasetHeader | None:
    """The dataset row of `version`, whose `name` is the dataset's name (spec 6.2)."""
    return _current(version, DatasetHeader).first()


def model_elements(version: Version) -> models.QuerySet:
    """The current models of `version`."""
    return _current(version, ModelElement)


def property_elements(version: Version, model_uuid: str) -> models.QuerySet:
    """The current properties of the model `model_uuid` in `version`."""
    return _current(version, PropertyElement).filter(model_uuid=model_uuid)


def base_element(version: Version, model_uuid: str) -> BaseElement | None:
    """The base row of the model `model_uuid` in `version`, None when the model has no base."""
    return _current(version, BaseElement).filter(model_uuid=model_uuid).first()


def prefix_is_known(version: Version, name: str) -> bool:
    """True when `version` has a prefix called `name`."""
    return _current(version, PrefixElement).filter(name=name).exists()


def param_lines(version: Version, param_uuid: str) -> list[ParamItemElement]:
    """The lines of a param in `version` (spec 6.9), in their order (`VersionElement.index`)."""
    rows = list(
        VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(ParamItemElement), current_id__isnull=False
        ).order_by("index", "pk")
    )
    items = ParamItemElement.objects.in_bulk([row.current_id for row in rows])
    return [
        items[row.current_id]
        for row in rows
        if row.current_id in items and items[row.current_id].param_uuid == param_uuid
    ]
