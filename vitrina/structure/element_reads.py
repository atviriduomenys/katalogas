"""The reads that the structure pages share: a version's element row, its child and its implied values (spec 5.9, 6.2).

The structure views and forms read here, and not `Metadata` or the legacy tables. The access and visibility values of an
element are strings (`"public"`), and the forms and views compare them on the `Metadata` scale (ints), so they are mapped here.
"""

from __future__ import annotations

from collections.abc import Iterable

from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import Exists, OuterRef, Q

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


def version_property_elements(version: Version) -> models.QuerySet:
    """The current properties of every model of `version`."""
    return _current(version, PropertyElement)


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


def property_enum(version: Version, property_uuid: str) -> EnumElement | None:
    """The list of the values of the property `property_uuid` (its enum, with no name), None when it has none."""
    from vitrina.structure.services import enum_uuid  # services imports this module

    return element_child(version, EnumElement, enum_uuid(property_uuid, ""))


def enum_item_element(version: Version, list_uuid: str, item_uuid: str) -> EnumItemElement | None:
    """The item `item_uuid` of the list `list_uuid`. An inline item has no name, so its uuid is its key (spec 6.9)."""
    item = element_child(version, EnumItemElement, item_uuid)
    return item if item is not None and item.enum_uuid == list_uuid else None


def scope_element(version: Version, model_uuid: str, name: str) -> ModelScopeElement | None:
    """The scope of the model `model_uuid` with that name (its `ref`, spec 6.9). Looked up by the copies (spec 6.2)."""
    return _by_copies(version, ModelScopeElement, name, parent_uuid=model_uuid)


def scope_elements(version: Version, model_uuid: str) -> list[ModelScopeElement]:
    """The scopes of the model `model_uuid` in `version`, in their index order (spec 6.9, D-003)."""
    scopes = list(_current(version, ModelScopeElement).filter(model_uuid=model_uuid))
    index = dict(
        VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(ModelScopeElement),
            current_id__in=[scope.pk for scope in scopes],
        ).values_list("current_id", "index")
    )
    return sorted(scopes, key=lambda scope: (index.get(scope.pk) is None, index.get(scope.pk) or 0, scope.pk))


def param_element(version: Version, owner_uuid: str, name: str) -> ParamElement | None:
    """The param of the owner `owner_uuid` (the dataset header, a model or a resource) with that name."""
    return _current(version, ParamElement).filter(owner_uuid=owner_uuid, name=name).first()


def distribution_element(version: Version, name: str) -> DistributionElement | None:
    """The resource (distribution) of `version` with that name, unique within a version (spec 6.2)."""
    return _by_copies(version, DistributionElement, name)


def param_elements(version: Version, owner_uuid: str) -> list[ParamElement]:
    """The params of the owner `owner_uuid` (a resource, a model or the header) in `version`, by name (spec 6.9)."""
    return list(_current(version, ParamElement).filter(owner_uuid=owner_uuid).order_by("name"))


def distribution_uuid(version: Version, name: str) -> str | None:
    """The uuid of the resource (distribution) `name` of `version`, the owner of its params (spec 6.9)."""
    row = distribution_element(version, name)
    return _uuid_of(version, row) if row is not None else None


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


def base_model_element(version: Version, model_uuid: str) -> tuple[Version, str, ModelElement] | None:
    """The model the base of `model_uuid` names, with its version and uuid (spec 5.8).

    It is looked up in `version` first, then in the latest released version of the dataset (as `resolve_base_model`).
    None when the model has no base, or the base model is not found.
    """
    from vitrina.structure.services import latest_released_version  # services imports this module

    base = base_element(version, model_uuid)
    if base is None or not base.name:
        return None
    model = model_element(version, base.name)
    if model is not None:
        return version, _uuid_of(version, model), model
    released = latest_released_version(version.dataset)
    if released is None or released.pk == version.pk:
        return None
    model = model_element(released, base.name)
    return (released, _uuid_of(released, model), model) if model is not None else None


def base_chain(version: Version, model_uuid: str) -> list[tuple[Version, str, ModelElement]]:
    """The bases of `model_uuid`, nearest first, each with its version and uuid (spec 5.8). A cycle stops the walk."""
    chain = []
    seen = {(version.pk, model_uuid)}
    current = (version, model_uuid)
    while (found := base_model_element(*current)) is not None:
        if (found[0].pk, found[1]) in seen:
            break
        seen.add((found[0].pk, found[1]))
        chain.append(found)
        current = (found[0], found[1])
    return chain


def nearest_base_properties(version: Version, model_uuid: str) -> dict[str, tuple[str, PropertyElement]]:
    """Per name, the property of the nearest model of the base chain of `model_uuid` that has it: (model uuid, element).

    The "Pridėti" button and the inherit route both take the property from here (spec 6.9, base property buttons).
    """
    found: dict[str, tuple[str, PropertyElement]] = {}
    for base_version, base_uuid, _ in base_chain(version, model_uuid):
        for prop in property_elements(base_version, base_uuid):
            found.setdefault(prop.name, (base_uuid, prop))
    return found


def _uuid_of(version: Version, model: models.Model) -> str:
    """The uuid of the current row `model` in `version`."""
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(type(model)), current_id=model.pk
    ).uuid


def props_excluding_base(version: Version, model_uuid: str) -> models.QuerySet:
    """The properties of `model_uuid` whose names no base of the model has (spec 5.8, the own properties)."""
    names = {
        name
        for base_version, base_uuid, _ in base_chain(version, model_uuid)
        for name in property_elements(base_version, base_uuid).values_list("name", flat=True)
    }
    return property_elements(version, model_uuid).exclude(name__in=names)


def model_access(version: Version, model_uuid: str) -> int | None:
    """The highest access of the properties of `model_uuid`, on the `Metadata` scale; None without an access value."""
    levels = [access_level(p.access) for p in property_elements(version, model_uuid)]
    levels = [level for level in levels if level is not None]
    return max(levels) if levels else None


def model_levels(version: Version, model_uuid: str) -> list[int]:
    """The level of the model `model_uuid`, of each of its properties and of its base row, each once: the given level,
    else the implied one (the levels the average is taken of, spec 5.9, D-070).
    """
    rows = [element_child(version, ModelElement, model_uuid), *property_elements(version, model_uuid)]
    base = base_element(version, model_uuid)
    if base is not None:
        rows.append(base)
    levels = []
    for row in rows:
        if row is None:
            continue
        level = row.level_given if row.level_given is not None else implied_of(version, row.uuid).get("level")
        if level is not None:
            levels.append(level)
    return levels


def model_average_level(version: Version | None, model_uuid: str) -> int | None:
    """The average of the levels of the model `model_uuid` (spec 5.9): `model_levels`, rounded.

    None when the model has no key or no level.
    """
    if version is None or not model_uuid:
        return None
    levels = model_levels(version, model_uuid)
    return round(sum(levels) / len(levels)) if levels else None


def version_levels(version: Version) -> list[int]:
    """The level of each model, property and base row of `version` (spec 5.9, D-070): `level_given`, else the implied `level`."""
    types = [ModelElement, PropertyElement, BaseElement]
    rows = list(
        VersionElement.objects.filter(
            version=version,
            element_type__in=[ContentType.objects.get_for_model(model) for model in types],
            current_id__isnull=False,
        )
    )
    levels = []
    for model in types:
        content_type = ContentType.objects.get_for_model(model)
        elements = model.objects.in_bulk([row.current_id for row in rows if row.element_type_id == content_type.pk])
        for row in rows:
            if row.element_type_id != content_type.pk or row.current_id not in elements:
                continue
            level = elements[row.current_id].level_given
            if level is None:
                level = (row.implied or {}).get("level")
            if level is not None:
                levels.append(level)
    return levels


def key_search(queryset: models.QuerySet, term: str, element_type: type[models.Model]) -> models.QuerySet:
    """The rows of `queryset` (legacy models or properties) whose element row (found by the key, D-065) has a name or a
    title that contains each word of `term`.
    """
    translation = element_type._parler_meta.root_model
    key_rows = VersionElement.objects.filter(
        version_id=OuterRef("metadata_version_id"),
        uuid=OuterRef("element_uuid"),
        element_type=ContentType.objects.get_for_model(element_type),
        current_id__isnull=False,
    )
    for word in term.split():
        titled = translation.objects.filter(title__icontains=word).values("master_id")
        queryset = queryset.filter(
            Exists(key_rows.filter(name__icontains=word)) | Exists(key_rows.filter(current_id__in=titled))
        )
    return queryset


def prefix_element(version: Version, name: str) -> PrefixElement | None:
    """The prefix of `version` called `name`."""
    return _current(version, PrefixElement).filter(name=name).first()


def prefix_is_known(version: Version, name: str) -> bool:
    """True when `version` has a prefix called `name`."""
    return _current(version, PrefixElement).filter(name=name).exists()


def param_line_rows(version: Version, param_uuid: str) -> list[VersionElement]:
    """The current rows of the lines of a param in `version` (spec 6.9), in their order (`VersionElement.index`, unindexed last)."""
    rows = list(
        VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(ParamItemElement), current_id__isnull=False
        ).order_by("index", "pk")
    )
    items = ParamItemElement.objects.in_bulk([row.current_id for row in rows])
    return [row for row in rows if row.current_id in items and items[row.current_id].param_uuid == param_uuid]


def param_lines(version: Version, param_uuid: str) -> list[ParamItemElement]:
    """The lines of a param in `version` (spec 6.9), in their order (`VersionElement.index`)."""
    rows = param_line_rows(version, param_uuid)
    items = ParamItemElement.objects.in_bulk([row.current_id for row in rows])
    return [items[row.current_id] for row in rows]


def datasets_with_models(dataset_pks: Iterable[int]) -> set[int]:
    """The datasets among `dataset_pks` whose current version (`Dataset.latest_version`, spec 6.9) has a model row.

    Two queries whatever the number of datasets (D-031): the latest version of each dataset, then their model rows.
    """
    pks = set(dataset_pks)
    if not pks:
        return set()
    latest: dict[int, int] = {}
    versions = Version.objects.filter(dataset_id__in=pks).order_by("dataset_id", "-major", "-minor", "-patch", "-id")
    for version_id, dataset_id in versions.values_list("id", "dataset_id"):
        latest.setdefault(dataset_id, version_id)
    with_models = VersionElement.objects.filter(
        version_id__in=list(latest.values()),
        element_type=ContentType.objects.get_for_model(ModelElement),
        current_id__isnull=False,
    ).values_list("version_id", flat=True)
    dataset_of = {version_id: dataset_id for dataset_id, version_id in latest.items()}
    return {dataset_of[version_id] for version_id in with_models.distinct()}


def current_version_ids(dataset_pks: Iterable[int]) -> dict[int, int]:
    """The current version of each dataset among `dataset_pks`: `Dataset.latest_version` (D-030), by dataset id. One query."""
    ids: dict[int, int] = {}
    versions = Version.objects.filter(dataset_id__in=dataset_pks).order_by(
        "dataset_id", "-major", "-minor", "-patch", "-id"
    )
    for version_id, dataset_id in versions.values_list("id", "dataset_id"):
        ids.setdefault(dataset_id, version_id)
    return ids


def current_model_names(dataset_pks: Iterable[int]) -> list[str]:
    """The full names of the models of the current version of each dataset (D-030), from the element rows."""
    version_ids = list(current_version_ids(dataset_pks).values())
    return list(
        VersionElement.objects.filter(
            version_id__in=version_ids,
            element_type=ContentType.objects.get_for_model(ModelElement),
            current_id__isnull=False,
        ).values_list("name", flat=True)
    )


def current_header_names(dataset_pks: Iterable[int]) -> dict[int, str]:
    """The name of the header of the current version of each dataset among `dataset_pks` (D-030), by dataset id. Two queries."""
    versions = current_version_ids(list(dataset_pks))
    names = dict(
        VersionElement.objects.filter(
            version_id__in=list(versions.values()),
            element_type=ContentType.objects.get_for_model(DatasetHeader),
            current_id__isnull=False,
        ).values_list("version_id", "name")
    )
    return {dataset_id: names[version_id] for dataset_id, version_id in versions.items() if version_id in names}


def header_rows_named(name: str) -> models.QuerySet:
    """The current header rows of the datasets named `name`, in every version (D-032), with their version."""
    return VersionElement.objects.filter(
        element_type=ContentType.objects.get_for_model(DatasetHeader),
        current_id__isnull=False,
        name=name,
    ).select_related("version")


def current_property_elements(dataset_pks: Iterable[int]) -> list[tuple[int, PropertyElement]]:
    """The properties of the current version of each dataset among `dataset_pks` (D-030), with the dataset id."""
    versions = current_version_ids(list(dataset_pks))
    dataset_of = {version_id: dataset_id for dataset_id, version_id in versions.items()}
    rows = list(
        VersionElement.objects.filter(
            version_id__in=list(versions.values()),
            element_type=ContentType.objects.get_for_model(PropertyElement),
            current_id__isnull=False,
        ).values_list("version_id", "current_id")
    )
    elements = PropertyElement.objects.in_bulk([current_id for _, current_id in rows])
    return [(dataset_of[version_id], elements[current_id]) for version_id, current_id in rows if current_id in elements]


def dataset_model_rows(dataset) -> models.QuerySet:
    """The model rows of every version of `dataset` (current rows only), with their version."""
    return VersionElement.objects.filter(
        version__dataset=dataset,
        element_type=ContentType.objects.get_for_model(ModelElement),
        current_id__isnull=False,
    ).select_related("version")


def is_request_row(row: VersionElement) -> bool:
    """A current model or property row: the only rows that take a comment or a request (D-058)."""
    if row.current_id is None:
        return False
    types = {ContentType.objects.get_for_model(ModelElement).pk, ContentType.objects.get_for_model(PropertyElement).pk}
    return row.element_type_id in types


def element_request_uuids(version: Version) -> models.QuerySet:
    """The uuids of the current model and property rows of `version`: the request key of an element (D-036)."""
    return VersionElement.objects.filter(
        version=version,
        element_type__in=[
            ContentType.objects.get_for_model(ModelElement),
            ContentType.objects.get_for_model(PropertyElement),
        ],
        current_id__isnull=False,
    ).values("uuid")


def datasets_of_element_requests(uuids: Iterable[str]) -> set[int]:
    """The datasets whose current version (D-030) has a current model or property row with one of `uuids` (D-036). Two queries."""
    uuids = list(uuids)
    if not uuids:
        return set()
    rows = list(
        VersionElement.objects.filter(
            uuid__in=uuids,
            element_type__in=[
                ContentType.objects.get_for_model(ModelElement),
                ContentType.objects.get_for_model(PropertyElement),
            ],
            current_id__isnull=False,
        ).values_list("version_id", "version__dataset_id")
    )
    current = current_version_ids({dataset_id for _, dataset_id in rows})
    return {dataset_id for version_id, dataset_id in rows if current.get(dataset_id) == version_id}


def resource_element(version: Version | None, uuid: str | None) -> DistributionElement | None:
    """The resource row of `version` with the element uuid `uuid` (the `DatasetDistribution.element_uuid`, D-028)."""
    if version is None or not uuid:
        return None
    return element_child(version, DistributionElement, uuid)
