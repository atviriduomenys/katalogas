import csv
import datetime
import json
import logging
import uuid
from dataclasses import dataclass
from io import StringIO
from json import JSONDecodeError
from collections.abc import Mapping, Sequence
from typing import Any, Callable, Union, Tuple, List, Dict, Generator
from functools import lru_cache, cache
from urllib.parse import quote


import requests
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db.models import Exists, F, Max, OuterRef, Q, Prefetch, QuerySet
from parler.models import TranslatableModel
from pyproj import Transformer

import vitrina.datasets.structure as struct

from django.contrib.contenttypes.models import ContentType
from django.db import connection, models, transaction
from django.urls import reverse
from django.utils.translation import gettext, gettext_lazy as _, get_language, override

from vitrina import settings
from vitrina.classifiers.models import Status
from vitrina.comments.models import Comment
from vitrina.datasets.form_helpers import UAPI_CONCEPT_CODE
from vitrina.datasets.models import DatasetStructure, Dataset, DatasetRelation, DCATResourceSubclass, Relation
from vitrina.datasets.structure import detect_read_errors, read
from vitrina.helpers import get_encoding
from vitrina.orgs.services import (
    determine_user_role,
    MODEL_VISIBILITY_ACL,
    Action,
    PROPERTY_VISIBILITY_ACL,
    ENUM_VISIBILITY_ACL,
)
from vitrina.resources.models import DatasetDistribution, Format
from vitrina.settings import SPINTA_SERVER_URL
from vitrina.structure import ChangeKind, spinta as spinta_adapter
from vitrina.structure import access as structure_access
from vitrina.structure.changes import NOT_COMPARED, TRANSLATED_FIELDS, diff, kind_of
from vitrina.structure.header import header_index, implied_header
from vitrina.structure.helpers import get_type_repr, translation_map
from vitrina.structure.semver import VersionNumber
from vitrina.structure.element_reads import element_of  # noqa: F401 (re-exported)
from vitrina.structure.element_reads import base_element, model_elements, param_line_rows
from vitrina.structure.models import (
    Metadata,
    Model,
    Property,
    Prefix,
    Enum,
    EnumItem,
    PropertyList,
    Param,
    ParamItem,
    Base,
    DatasetHeader,
    Element,
    Manifest,
    ModelElement,
    ManifestState,
    PropertyElement,
    EnumElement,
    EnumItemElement,
    ParamElement,
    ParamItemElement,
    BaseElement,
    PrefixElement,
    ModelScopeElement,
    DistributionElement,
    StructureComment,
    Version,
    VersionStatus,
    ModelScope,
    ServiceMember,
    VersionElement,
)
from vitrina.tasks.models import Task
from vitrina.users.models import User
from spinta.core.context import create_context
from spinta.manifests.mermaid.helpers import write_mermaid_manifest
from spinta.manifests.components import ManifestPath
from spinta.cli.manifest import _read_and_return_manifest

logger = logging.getLogger(__name__)

# The element rows of a version by uuid (spec 6.2, D-017).
MetadataCache = Dict[str, VersionElement]

# The namespace of enum list uuids (spec 6.2). A list's uuid is its owner's uuid and its name, so it is the same in every
# version. Migration 0039 copies it.
ENUM_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://data.gov.lt/katalogas/enum")


def enum_uuid(owner_uuid: str, name: str) -> str:
    return str(uuid.uuid5(ENUM_NAMESPACE, json.dumps([owner_uuid, name])))


# The namespace of param uuids (spec 6.2, task 30). As for enum lists, a param's uuid is its owner's uuid and its name.
PARAM_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://data.gov.lt/katalogas/param")


def param_uuid(owner_uuid: str, name: str) -> str:
    return str(uuid.uuid5(PARAM_NAMESPACE, json.dumps([owner_uuid, name])))


# The namespace of base uuids of a model that shares its legacy Base row with an earlier model (spec 6.2, task 31).
BASE_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://data.gov.lt/katalogas/base")


def base_element_uuid(owner_uuid: str, base_uuid: str) -> str:
    return str(uuid.uuid5(BASE_NAMESPACE, json.dumps([owner_uuid, base_uuid])))


# The namespace of structure comment uuids (spec 6.2, task 35-0-1). A comment's uuid is its parent's uuid and its
# position under the parent (decision 1 of task 35-0-1, until decided), so it is the same in every import of a manifest.
COMMENT_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://data.gov.lt/katalogas/comment")


def comment_uuid(parent_uuid: str, position: int) -> str:
    return str(uuid.uuid5(COMMENT_NAMESPACE, json.dumps([parent_uuid, position])))


class _ProvisionalIndex:
    """The provisional index of the next enum row of an import. The enum rows come after the header, the models and the
    properties, so they take no number of theirs. `render_manifest` sets the document index (spec 6.5)."""

    def __init__(self, last: int) -> None:
        self.last = last

    def take(self) -> int:
        self.last += 1
        return self.last


def _enum_start_index(meta: struct.Dataset, version: Version, dataset: Dataset) -> int:
    """The index before the first enum row of an import: after the header, the models and their properties (spec 6.5)."""
    properties = sum(len(model.properties) for model in meta.models.values())
    return header_index(version, dataset.current_structure_id) + len(meta.models) + properties


def _metadata_uuid_key(value) -> str:
    """Normalize manifest vs DB metadata ids for dict lookups and uuid__in (CharField vs uuid.UUID)."""
    return str(value) if value is not None else ""


def _build_metadata_cache(
    dataset: Dataset,
    metadata_version: Version,
    metadata_objects: Sequence[Any] | None = None,
) -> MetadataCache:
    """The element rows of `metadata_version` by uuid, current or deleted (spec 6.2).

    `metadata_objects` limits the rows to the uuids of those objects (only their `uuid` is read). Returns ``{}`` for a
    brand-new version (no existing rows, so every item goes to the create path).
    """
    if not metadata_version or not metadata_version.pk:
        return {}

    rows = VersionElement.objects.filter(version=metadata_version)

    if metadata_objects is not None:
        metadata_uuids = list(
            dict.fromkeys(_metadata_uuid_key(meta.uuid) for meta in metadata_objects if getattr(meta, "uuid", None))
        )
        if not metadata_uuids:
            return {}
        rows = rows.filter(uuid__in=metadata_uuids)

    return {row.uuid: row for row in rows}


@cache
def _get_sys_user() -> User:
    user, _ = User.objects.get_or_create(email=settings.SYSTEM_USER_EMAIL)
    return user


class FrozenVersionError(Exception):
    """Raised when a write targets a version that is not a draft."""


def open_root_draft(dataset: Dataset) -> Version | None:
    """The open root draft of `dataset`, if any. A dataset has at most one (spec 6.2). Discontinued drafts are not open."""
    return Version.objects.filter(dataset=dataset, draft=True, parent__isnull=True, discontinued__isnull=True).first()


def latest_released_version(dataset: Dataset) -> Version | None:
    """The released version with the highest number (spec 5.2). Drafts are never a default parent."""
    return dataset.dataset_version.filter(draft=False).order_by("-major", "-minor", "-patch", "-id").first()


# Only datasets and series take an information system as base (spec 5.8). A UAPI service takes none.
BASED_SUBCLASSES = (DCATResourceSubclass.DATASET, DCATResourceSubclass.SERIES)


def information_system_above(resource: Dataset) -> Dataset | None:
    """The nearest information system ancestor of `resource` in the MP_Node tree, or None (spec 5.8).

    `get_ancestors()` is root first, so the walk starts from the deepest one. A UAPI service above a dataset is skipped.
    """
    if resource.subclass is None or resource.subclass.name not in BASED_SUBCLASSES:
        return None
    for ancestor in resource.get_ancestors().order_by("-depth").select_related("subclass"):
        if ancestor.subclass is not None and ancestor.subclass.is_information_system:
            return ancestor
    return None


def default_base(resource: Dataset) -> Version | None:
    """The latest released version of the information system above `resource` (spec 5.8, 6.9).

    None when there is no such system, or it has no released version: the pin then waits for a draft to be chosen.
    """
    information_system = information_system_above(resource)
    return latest_released_version(information_system) if information_system else None


def pin_base(version: Version, base: Version | None) -> Version:
    """Pins the information system version `base` as the base of the draft `version`, or clears it with None (spec 5.8).

    `base` must be a version of the information system above `version.dataset`. A draft may pin a draft. A released
    version is frozen, so its pin cannot change.
    """
    _ensure_draft(version)
    if base is not None:
        information_system = information_system_above(version.dataset)
        if information_system is None or base.dataset_id != information_system.pk:
            raise ValueError(f"Version {base.pk} is not a version of the information system of {version.dataset_id}.")
    version.base = base
    version.save(update_fields=["base"])
    return version


def create_draft(resource: Dataset, parent: Version | None = None) -> Version:
    """The open draft of `resource` on `parent`, created if there is none (spec 5.2, 6.2).

    `parent=None` is the root draft when `resource` has no released version, else the latest released version.
    An explicit parent must be a released version of `resource`.
    """
    with transaction.atomic():
        # Locks the resource, so two requests cannot create the same draft.
        Dataset.objects.select_for_update().get(pk=resource.pk)
        if parent is None:
            parent = latest_released_version(resource)
        elif parent.dataset_id != resource.pk or parent.draft:
            raise ValueError(f"Version {parent.pk} is not a released version of dataset {resource.pk}.")
        if parent is None:
            return open_root_draft(resource) or _new_draft(resource, None)
        return Version.objects.filter(parent=parent, draft=True).first() or _new_draft(resource, parent)


def _new_draft(resource: Dataset, parent: Version | None) -> Version:
    """A draft that shares the parent's elements. It takes the parent's numbers, base and Manifest."""
    number = parent.number if parent else VersionNumber(0, 0, 0)
    last_legacy_number = resource.dataset_version.aggregate(last=Max("version"))["last"] or 0
    draft = Version.objects.create(
        dataset=resource,
        parent=parent,
        draft=True,
        status=VersionStatus.DRAFT,
        version=last_legacy_number + 1,
        major=number.major,
        minor=number.minor,
        patch=number.patch,
        base=parent.base if parent else default_base(resource),
    )
    if parent is not None:
        _share_elements(parent, draft)
    if parent is not None and (parent_manifest := Manifest.objects.filter(version=parent).first()):
        if parent_manifest.state == ManifestState.DONE:
            Manifest.objects.create(
                version=draft,
                document=parent_manifest.document,
                spinta_version=parent_manifest.spinta_version,
                built_at=parent_manifest.built_at,
                stale=False,
                state=ManifestState.DONE,
            )
    return draft


def _share_elements(parent: Version, draft: Version) -> None:
    """Gives the draft the parent's elements, sharing their variations, in one INSERT ... SELECT (spec 6.2, 6.3).

    Deleted rows (`current` null) are not copied. `kind` and `change` start null, `implied` is copied (spec 6.2).
    """
    quote = connection.ops.quote_name
    table = quote(VersionElement._meta.db_table)
    columns = (
        "version_id",
        "element_type_id",
        "uuid",
        "name",
        "parent_uuid",
        "current_id",
        "previous_id",
        "change",
        "kind",
        "origin_id",
        "index",
        "implied",
    )
    sql = (
        f"INSERT INTO {table} ({', '.join(quote(column) for column in columns)}) "
        f"SELECT %s, element_type_id, uuid, name, parent_uuid, current_id, current_id, NULL, NULL, origin_id, "
        f"{quote('index')}, implied "
        f"FROM {table} WHERE version_id = %s AND current_id IS NOT NULL"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, [draft.pk, parent.pk])


def _ensure_draft(version: Version) -> None:
    if not version.draft:
        raise FrozenVersionError(f"Version {version.pk} is not a draft; only drafts can be changed.")


# UAPI data service membership (spec 5.5, 5.7). A legacy service has no versions and no members.


class ServiceMemberConflict(ValueError):
    """The service draft already has a draft of another version of the same dataset as its member (spec 5.7)."""


def is_uapi_service(resource: Dataset) -> bool:
    return (
        resource.subclass.name == DCATResourceSubclass.SERVICE
        and resource.conforms_to is not None
        and resource.conforms_to.code == UAPI_CONCEPT_CODE
    )


def service_of(dataset: Dataset) -> Dataset | None:
    """The UAPI data service that is the MP_Node parent of the child dataset `dataset`, or None (spec 5.7)."""
    if dataset.subclass.name != DCATResourceSubclass.DATASET:
        return None
    parent = dataset.get_parent()
    if parent is None or not is_uapi_service(parent):
        return None
    return parent


def open_draft_on(resource: Dataset, parent: Version | None) -> Version | None:
    """The open draft that `create_draft(resource, parent)` returns, or None when it would create one."""
    if parent is None:
        parent = latest_released_version(resource)
    if parent is None:
        return open_root_draft(resource)
    return Version.objects.filter(parent=parent, draft=True).first()


def check_member_conflict(service_draft: Version, version: Version) -> None:
    """Refuses a service draft that holds another draft of `version.dataset`. A released member is replaced."""
    conflict = (
        ServiceMember.objects.filter(service_version=service_draft, object=version.dataset)
        .exclude(version=version)
        .select_related("version")
        .first()
    )
    if conflict is not None and conflict.version.draft:
        raise ServiceMemberConflict(
            f"Service draft {service_draft.pk} already has draft {conflict.version.pk} of dataset {version.dataset_id}."
        )


def join_service(version: Version, service_version: Version | None = None) -> ServiceMember:
    """Makes the draft `version` a member of the service draft on `service_version` (spec 5.7).

    `service_version` is a released version of the service. None selects the latest one, or the service's root draft
    when it has none. The service draft is created or reused. A member that is a released version of the same dataset
    is replaced. A draft of another version of the dataset is refused. A membership in another service draft is moved.
    """
    _ensure_draft(version)
    service = service_of(version.dataset)
    if service is None:
        raise ValueError(f"Dataset {version.dataset_id} is not a child of a UAPI data service.")
    with transaction.atomic():
        service_draft = create_draft(service, service_version)
        check_member_conflict(service_draft, version)
        _leave_service_drafts(version, keep=service_draft)
        member, _ = ServiceMember.objects.update_or_create(
            service_version=service_draft,
            object=version.dataset,
            defaults={"version": version},
        )
        Manifest.objects.filter(version=service_draft).update(stale=True)
    return member


def _leave_service_drafts(version: Version, keep: Version) -> None:
    """Removes `version` from the service drafts other than `keep`. Each gets back its parent's member, if any (spec 5.7)."""
    memberships = ServiceMember.objects.filter(version=version).exclude(service_version=keep)
    for membership in memberships.select_related("service_version__parent"):
        old_draft = membership.service_version
        membership.delete()
        if old_draft.parent_id is not None:
            parent_member = ServiceMember.objects.filter(
                service_version_id=old_draft.parent_id, object=version.dataset
            ).first()
            if parent_member is not None:
                ServiceMember.objects.create(
                    service_version=old_draft, version=parent_member.version, object=version.dataset
                )
        Manifest.objects.filter(version=old_draft).update(stale=True)


# Reading history of one `uuid` (spec 6.2). Each question is one row of `version`, or none.


def _version_row(version: Version, uuid: str) -> QuerySet:
    return VersionElement.objects.filter(version=version, uuid=uuid)


def added_in(version: Version, uuid: str) -> VersionElement | None:
    """The row of `uuid` if `version` added it."""
    return _version_row(version, uuid).filter(previous_id__isnull=True).first()


def changed_in(version: Version, uuid: str) -> VersionElement | None:
    """The row of `uuid` if `version` changed it. `row.change` gives the old and new value of each field."""
    return (
        _version_row(version, uuid)
        .filter(kind__isnull=False, previous_id__isnull=False, current_id__isnull=False)
        .first()
    )


def broken_in(version: Version, uuid: str) -> VersionElement | None:
    """The row of `uuid` if `version` changed it backward-incompatibly (MAJOR)."""
    return _version_row(version, uuid).filter(kind=ChangeKind.MAJOR, current_id__isnull=False).first()


def origin_in(version: Version, uuid: str) -> Version | None:
    """The version where `uuid` was added, or last broken (MAJOR), or deleted, as seen from `version`."""
    row = _version_row(version, uuid).select_related("origin").first()
    return row.origin if row else None


def deleted_in(version: Version, uuid: str) -> VersionElement | None:
    """The row of `uuid` if `version` deleted it. For the previous MAJOR, pass the first version of the new MAJOR."""
    return _version_row(version, uuid).filter(current_id__isnull=True).first()


@dataclass(frozen=True)
class FieldChange:
    """A changed field of an element, with its old and new value (spec 6.2)."""

    name: str
    label: str
    old: Any
    new: Any


@dataclass(frozen=True)
class FieldValue:
    """A field of a deleted element, with its last value."""

    name: str
    label: str
    value: Any


@dataclass(frozen=True)
class ElementChange:
    """A row of the version page (spec 5.6). `changes` is filled for a changed element, `content` for a deleted one."""

    row: VersionElement
    type_label: str
    title: str
    changes: list[FieldChange]
    content: list[FieldValue]


@dataclass(frozen=True)
class VersionChanges:
    changed: list[ElementChange]
    added: list[ElementChange]
    deleted: list[ElementChange]


def version_changes(version: Version) -> VersionChanges:
    """What `version` changed, added and deleted: its rows with `kind` not null (spec 5.6, 6.2). Only its own rows are read."""
    rows = (
        VersionElement.objects.filter(version=version, kind__isnull=False)
        .select_related("element_type", "origin")
        .prefetch_related("current", "previous")
        .order_by(F("index").asc(nulls_last=True), "uuid")
    )
    changes = VersionChanges(changed=[], added=[], deleted=[])
    for row in rows:
        model = row.element_type.model_class()
        if row.current_id is None:
            element = row.previous
            item = ElementChange(row, _type_label(model), _title(element), [], _last_content(model, element))
            changes.deleted.append(item)
        elif row.previous_id is None:
            element = row.current
            changes.added.append(ElementChange(row, _type_label(model), _title(element), [], []))
        else:
            element = row.current
            fields = [
                FieldChange(name, _field_label(model, name), values["old"], values["new"])
                for name, values in sorted((row.change or {}).items())  # jsonb does not keep the key order
            ]
            changes.changed.append(ElementChange(row, _type_label(model), _title(element), fields, []))
    return changes


def _type_label(model: type[models.Model]) -> str:
    return str(model._meta.verbose_name)


def _field_label(model: type[models.Model], name: str) -> str:
    try:
        return str(model._meta.get_field(name).verbose_name)
    except FieldDoesNotExist:
        return name


def _title(element: models.Model) -> str:
    return getattr(element, "title", "") or element.name


def _last_content(model: type[models.Model], element: models.Model) -> list[FieldValue]:
    """The fields of a deleted element that have a value, as its last content (spec 5.6)."""
    return [
        FieldValue(field.attname, _field_label(model, field.attname), getattr(element, field.attname))
        for field in model._meta.concrete_fields
        if not field.primary_key
        and field.attname not in NOT_COMPARED
        and getattr(element, field.attname) not in (None, "")
    ]


# Writers of draft elements (spec 6.3). The only place that writes VersionElement rows and element variations.

# Text columns that are NOT NULL with default "" (spec 6.2). A null from a form is stored as "" (spec 6.3).
TEXT_FIELDS = frozenset({"title", "description", "uri", "eli"})


def element_models() -> list[type[models.Model]]:
    """The concrete element tables: every concrete subclass of `Element` (spec 6.2)."""
    found, todo = [], list(Element.__subclasses__())
    while todo:
        model = todo.pop()
        if not model._meta.abstract:
            found.append(model)
        todo.extend(model.__subclasses__())
    return found


def _translated_fields(model: type[models.Model]) -> tuple[str, ...]:
    """The translated fields of a model, `title` and `description` (spec 6.2). Parler keeps them in a table per language."""
    if not issubclass(model, TranslatableModel):
        return ()
    return tuple(sorted(name for name in model._parler_meta.get_all_fields() if name in TRANSLATED_FIELDS))


def _writable_fields(model: type[models.Model]) -> frozenset[str]:
    """The fields a writer sets. `uuid` is the row's identity, so it is not one of them."""
    concrete = (f.attname for f in model._meta.concrete_fields if not f.primary_key and f.attname != "uuid")
    return frozenset(concrete) | frozenset(_translated_fields(model))


def _content(element: models.Model) -> dict[str, Any]:
    content = {f.attname: getattr(element, f.attname) for f in element._meta.concrete_fields if not f.primary_key}
    for name in _translated_fields(type(element)):
        content[name] = translation_map(element, name)
    return content


def _normalised(model: type[models.Model], values: Mapping[str, Any]) -> dict[str, Any]:
    """The values with a missing text as "". A translated field is a map of language to text (a patch, see `_merged`)."""
    unknown = set(values) - _writable_fields(model)
    if unknown:
        raise ValueError(f"{model.__name__} has no writable field {', '.join(sorted(unknown))}.")
    translated = _translated_fields(model)
    return {
        name: {lang: text or "" for lang, text in (value or {}).items()}
        if name in translated
        else ("" if value is None and name in TEXT_FIELDS else value)
        for name, value in values.items()
    }


def _merged(
    current: Mapping[str, Mapping[str, str]], patch: Mapping[str, Mapping[str, str]]
) -> dict[str, dict[str, str]]:
    """The full text of each translated field in `patch`, with the languages it names changed (spec 6.9).

    A language that the patch gives with an empty text is removed. A language it does not name keeps its text.
    """
    merged = {}
    for name, texts in patch.items():
        full = dict(current.get(name, {}))
        for language, text in texts.items():
            if text:
                full[language] = text
            else:
                full.pop(language, None)
        merged[name] = full
    return merged


def _store_translations(element: models.Model, texts: Mapping[str, Mapping[str, str]]) -> None:
    """Writes the full text of each translated field in `texts`, one row per language (spec 6.2, 6.9).

    A language with no text left in any translated field has no row. The other translated fields keep their texts.
    """
    if not texts:
        return
    rows = {t.language_code: t for t in element.translations.all()}
    translation = type(element)._parler_meta.root_model
    for language in set(rows) | {lang for values in texts.values() for lang in values}:
        row = rows.get(language) or translation(master=element, language_code=language)
        for name in texts:
            setattr(row, name, texts[name].get(language, ""))
        if any(getattr(row, name) for name in _translated_fields(type(element))):
            row.save()
        elif row.pk is not None:
            row.delete()


def _copies(element: models.Model) -> dict[str, str]:
    """The `VersionElement` copies of the element's name, and of its parent link for a scope (spec 6.2, 6.9)."""
    parent = element.model_uuid if isinstance(element, ModelScopeElement) else ""
    return {"name": element.name or "", "parent_uuid": parent}


def _element_row(version: Version, uuid: str) -> VersionElement:
    """The row of `uuid` in the draft, locked for the write. A deleted element has a row too."""
    row = VersionElement.objects.select_for_update().filter(version=version, uuid=uuid).first()
    if row is None:
        raise ValueError(f"Version {version.pk} has no element {uuid}.")
    return row


def _used_outside(version: Version, element: models.Model) -> bool:
    """True when another version holds `element` as current or previous. Such a variation is never edited in place."""
    content_type = ContentType.objects.get_for_model(element)
    holders = VersionElement.objects.filter(element_type=content_type).filter(
        Q(current_id=element.pk) | Q(previous_id=element.pk)
    )
    return holders.exclude(version=version).exists()


def _variation_copy(element: models.Model) -> models.Model:
    """A new variation with the same content and `uuid`, to be edited instead of `element`."""
    model = type(element)
    copy = model(**{f.attname: getattr(element, f.attname) for f in model._meta.concrete_fields if not f.primary_key})
    copy.save()
    content = _content(element)
    _store_translations(copy, {name: content[name] for name in _translated_fields(model)})
    return copy


def _recompute(row: VersionElement) -> None:
    """Sets `change`, `kind` and `origin` of a draft row against its parent variation (spec 6.3, 6.7).

    Only the given fields: the implied part is set by the post-processing job (spec 6.5).
    """
    draft = row.version
    if row.previous_id is None:
        row.change, row.kind, row.origin = None, ChangeKind.MINOR, draft
        return
    model = row.element_type.model_class()
    previous = model.objects.get(pk=row.previous_id)
    current = model.objects.get(pk=row.current_id)
    row.change = diff(_content(previous), _content(current))
    _set_kind(row, _parent_row(row))


def _parent_row(row: VersionElement) -> VersionElement | None:
    """The row of the same `uuid` in the parent of the draft of `row` (spec 6.3)."""
    return VersionElement.objects.filter(version_id=row.version.parent_id, uuid=row.uuid).first()


def _set_kind(row: VersionElement, parent: VersionElement | None) -> None:
    """Sets `kind` from `change`, and `origin` (spec 6.3, 6.7).

    The draft on MAJOR, the parent's when nothing changed, and kept on MINOR or PATCH.
    """
    row.kind = kind_of(row.change)
    if row.kind == ChangeKind.MAJOR:
        row.origin_id = row.version_id
    elif row.kind is None and parent is not None:
        # Equal to the parent again: the origin is the parent's (spec 6.3).
        row.origin_id = parent.origin_id


def record_implied(version: Version, implied: Mapping[int, Mapping[str, Any]]) -> None:
    """Writes the implied values of the own elements of the draft or released `version`, then recomputes its changes.

    `implied` maps each element index of the Manifest document to its implied values (spec 6.5). A row with no index,
    and a deleted row, gets null. Only the rows whose value differs are written. Then `change`, `kind` and `origin` of
    each row with a `previous` and a `current` are computed again against the parent's rows, with the implied part
    (spec 6.3, 6.5, 6.7).
    """
    rows = list(VersionElement.objects.filter(version=version).prefetch_related("current", "previous"))
    header_type = ContentType.objects.get_for_model(DatasetHeader)
    written = []
    for row in rows:
        value = implied.get(row.index) if row.current_id is not None and row.index is not None else None
        if row.current_id is not None and row.element_type_id == header_type.pk:
            # The header's rule values (spec 6.9) take the place of the same fields that Spinta derived.
            value = {**(value or {}), **implied_header(version)}
        if row.implied != value:
            row.implied = value
            written.append(row)
    VersionElement.objects.bulk_update(written, ["implied"])

    parents = {}
    if version.parent_id is not None:
        parents = {parent.uuid: parent for parent in VersionElement.objects.filter(version_id=version.parent_id)}
    changed = []
    for row in rows:
        if row.previous_id is None or row.current_id is None:
            continue
        parent = parents.get(row.uuid)
        before = (row.change, row.kind, row.origin_id)
        row.change = diff(
            _content(row.previous),
            _content(row.current),
            parent.implied if parent is not None else None,
            row.implied,
        )
        _set_kind(row, parent)
        if (row.change, row.kind, row.origin_id) != before:
            changed.append(row)
    VersionElement.objects.bulk_update(changed, ["change", "kind", "origin"])


def _mark_changed(version: Version) -> None:
    """A write makes the draft's Manifest stale and starts its job after commit (spec 6.5)."""
    from vitrina.structure.manifest_build import schedule_manifest_job  # manifest_build imports this module

    Manifest.objects.filter(version=version).update(stale=True)
    schedule_manifest_job(version.pk)


def write_structure_errors(version: Version, messages: list[str]) -> None:
    """Replaces the `STRUCTURE_ERROR` comments of `version` with one comment per message (spec 6.5)."""
    ct = ContentType.objects.get_for_model(Version)
    Comment.objects.filter(content_type=ct, object_id=version.pk, type=Comment.STRUCTURE_ERROR).delete()
    sys_user = _get_sys_user()
    for body in messages:
        Comment.objects.create(
            user=sys_user, content_type=ct, object_id=version.pk, type=Comment.STRUCTURE_ERROR, body=body
        )


def _param_owner_errors(state: struct.State) -> list[str]:
    """The errors of the params a dataset or a model has in the file. A param belongs to a resource, so none is written (spec 6.9)."""
    errors = []
    for owner in [*state.manifest.datasets.values(), *state.manifest.models.values()]:
        for name in owner.params:
            if isinstance(owner, struct.Dataset):
                errors.append(
                    _('Parametras "{0}" negali būti duomenų rinkinio dalis, parametrai priklauso ištekliams.').format(
                        name
                    )
                )
            else:
                errors.append(
                    _('Parametras "{0}" negali būti modelio "{1}" dalis, parametrai priklauso ištekliams.').format(
                        name, owner.name
                    )
                )
    return errors


def store_import_errors(version: Version, messages: list[str]) -> None:
    """Keeps the messages of the `lang` rows that the import ignored, as the errors of `version` (spec 6.9).

    They are written now, and kept on the Manifest, so every post-processing run keeps them. The next import replaces them.
    The job that the import starts restores the errors of the check.
    """
    previous = Manifest.objects.filter(version=version).values_list("import_errors", flat=True).first() or []
    if not messages and not previous:
        return
    manifest, _ = Manifest.objects.get_or_create(version=version)
    manifest.import_errors = list(messages)
    manifest.save(update_fields=["import_errors"])
    write_structure_errors(version, list(messages))
    _mark_changed(version)


def add_element(
    version: Version,
    model: type[models.Model],
    values: Mapping[str, Any],
    index: int | None = None,
    element_uuid: str | None = None,
) -> VersionElement:
    """Adds an element to the draft `version`: a new variation, and a row with no `previous` (spec 6.3)."""
    _ensure_draft(version)
    element_uuid = element_uuid or str(uuid.uuid4())
    with transaction.atomic():
        if VersionElement.objects.filter(version=version, uuid=element_uuid).exists():
            raise ValueError(f"Version {version.pk} already has element {element_uuid}.")
        values = _normalised(model, values)
        translated = {name: values.pop(name) for name in _translated_fields(model) if name in values}
        element = model(**values)
        if "uuid" in {f.attname for f in model._meta.concrete_fields}:
            element.uuid = element_uuid
        element.save()
        _store_translations(element, translated)
        row = VersionElement.objects.create(
            version=version,
            element_type=ContentType.objects.get_for_model(model),
            uuid=element_uuid,
            current_id=element.pk,
            kind=ChangeKind.MINOR,
            origin=version,
            index=index,
            **_copies(element),
        )
        _mark_changed(version)
    return row


def add_inline_enum_item(
    version: Version,
    owner_uuid: str,
    item_uuid: str,
    *,
    prepare: str,
    source: str,
    access: Any,
    visibility: Any,
    status: Status | None,
    eli: str,
    title: str,
    description: str,
) -> VersionElement:
    """Adds an inline item of the property `owner_uuid` to the draft, and its list if missing (spec 6.9, D-012).

    `access` and `visibility` are the legacy integers, stored as the element strings. The new item has no index until the
    manifest is rendered, so it is listed last.
    """
    list_uuid = enum_uuid(owner_uuid, "")
    list_values = {"name": "", "owner_uuid": owner_uuid}
    list_row = VersionElement.objects.filter(version=version, uuid=list_uuid).first()
    if list_row is None:
        add_element(version, EnumElement, list_values, element_uuid=list_uuid)
    elif list_row.current_id is None:
        edit_element(version, list_uuid, list_values, index=0)  # a list has no index in the manifest (spec 6.2)
    values = {
        "name": "",
        "uri": "",
        "enum_uuid": list_uuid,
        "ref": "",
        **inline_item_values(
            prepare=prepare,
            source=source,
            access=access,
            visibility=visibility,
            status=status,
            eli=eli,
            title=title,
            description=description,
        ),
    }
    return add_element(version, EnumItemElement, values, element_uuid=item_uuid)


def inline_item_values(
    *,
    prepare: str | None,
    source: str | None,
    access: Any,
    visibility: Any,
    status: Status | None,
    eli: str | None,
    title: str | None,
    description: str | None,
) -> dict[str, Any]:
    """The element values of an inline enum item, as the add and the change write them (spec 6.9, D-012, D-013).

    `access` and `visibility` are the legacy integers, stored as the element strings. The text is in the active language.
    """
    language = get_language() or settings.LANGUAGE_CODE
    return {
        "prepare": prepare or "",
        "source": source or "",
        "status": status.codename if status else "",
        "access": _get_access(_int_or_none(access)),
        "visibility": _get_visibility(_int_or_none(visibility)),
        "eli": eli or "",
        "title": {language: title or ""},
        "description": {language: description or ""},
    }


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def edit_element(version: Version, uuid: str, values: Mapping[str, Any], index: int | None = None) -> VersionElement:
    """Writes `values` to element `uuid` of the draft `version` (spec 6.3).

    Forks the variation only when another version holds it, and changes nothing when every value is equal. A deleted
    element is restored as its parent variation, so the restore needs `index` (spec 6.3, restore rule).
    """
    _ensure_draft(version)
    with transaction.atomic():
        row = _element_row(version, uuid)
        model = row.element_type.model_class()
        values = _normalised(model, values)
        if row.current_id is None:
            if index is None or row.previous_id is None:
                raise ValueError(f"Element {uuid} is deleted. Restoring it needs an index.")
            row.current_id, row.index = row.previous_id, index
        current = model.objects.get(pk=row.current_id)
        content = _content(current)
        patch = {name: values.pop(name) for name in _translated_fields(model) if name in values}
        texts = _merged({name: content[name] for name in patch}, patch)
        changes = {name: value for name, value in values.items() if getattr(current, name) != value}
        text_changes = {name: text for name, text in texts.items() if content[name] != text}
        if changes or text_changes:
            if _used_outside(version, current):
                current = _variation_copy(current)
                row.current_id = current.pk
            for name, value in changes.items():
                setattr(current, name, value)
            current.save()
            _store_translations(current, texts)
        for field, value in _copies(current).items():
            setattr(row, field, value)
        _recompute(row)
        row.save()
        _mark_changed(version)
    return row


def delete_element(version: Version, uuid: str) -> VersionElement | None:
    """Deletes element `uuid` in the draft `version` (spec 6.3).

    The row keeps `previous` and gets the deletion fields, and no implied values. An element the draft added has no
    `previous`, so its row is removed, and None is returned.
    """
    _ensure_draft(version)
    with transaction.atomic():
        row = _element_row(version, uuid)
        if row.current_id is None:
            raise ValueError(f"Element {uuid} is already deleted.")
        if row.previous_id is None:
            row.delete()
            _mark_changed(version)
            return None
        row.current_id = None
        row.kind = ChangeKind.MAJOR
        row.origin = version
        row.change = None
        row.index = None
        row.implied = None
        row.save()
        _mark_changed(version)
    return row


def reorder(version: Version, uuid: str, index: int) -> VersionElement:
    """Moves element `uuid` of the draft `version` to `index`. Only the draft's row changes (spec 6.3, 6.7)."""
    _ensure_draft(version)
    with transaction.atomic():
        row = _element_row(version, uuid)
        if row.current_id is None:
            raise ValueError(f"Element {uuid} is deleted and has no position.")
        row.index = index
        row.save(update_fields=["index"])
        _mark_changed(version)
    return row


def remove_orphan_variations() -> dict[str, int]:
    """Deletes the element variations that no VersionElement row holds, per element table (spec 6.3).

    Returns the number removed per model label. Only `Element` tables are read, so other tables are never touched.
    """
    removed = {}
    for model in element_models():
        refs = VersionElement.objects.filter(element_type=ContentType.objects.get_for_model(model))
        orphans = model.objects.filter(
            ~Exists(refs.filter(current_id=OuterRef("pk"))), ~Exists(refs.filter(previous_id=OuterRef("pk")))
        )
        with transaction.atomic():
            removed[model._meta.label] = orphans.delete()[1].get(model._meta.label, 0)
    return removed


def release_draft(
    version: Version, number: VersionNumber, released: datetime.datetime, description: str | None
) -> Version:
    """Turns the open draft `version` into the released version `number`, in place (spec 5.4).

    The row and its URL stay, and no element is copied. The Manifest is built in the same transaction, so a failing
    build rolls the release back. Raises ReleaseBlocked when a check fails (spec 5.4, 6.7).
    """
    from vitrina.structure.manifest_build import build_manifest  # manifest_build imports this module
    from vitrina.structure.release_checks import (
        STRUCTURE_ERRORS_MESSAGE,
        ReleaseBlocked,
        ReleaseProblem,
        has_structure_errors,
        release_problems,
    )

    _ensure_draft(version)
    with transaction.atomic():
        if problems := release_problems(version, number):
            raise ReleaseBlocked(problems)
        version.draft = False
        # Not DRAFT, so the views and the Manifest that still read `status` treat it as released (task 25 removes that).
        version.status = VersionStatus.PRE_RELEASE
        version.major, version.minor, version.patch = number
        version.external_version = str(number)
        version.released = released
        version.description = description
        version.save()
        build_manifest(version)
        # The build stores the errors of a fresh check. A release with errors is rolled back (spec 6.7).
        if has_structure_errors(version):
            raise ReleaseBlocked([ReleaseProblem(None, STRUCTURE_ERRORS_MESSAGE)])
    return version


# Only these relations are pinned to a version (spec 6.4). SERVICE rows have no version.
PINNED_RELATIONS = (Relation.DEPENDENCY, Relation.RELATES_TO_INFORMATION_SYSTEM)


def add_relation(
    version: Version, relation: Relation, part_of: Dataset, target_version: Version | None = None
) -> DatasetRelation:
    """The relation from `version.dataset` to `part_of`, held by `version` (spec 6.4).

    A new row is pinned to `target_version`, or to the latest released version of `part_of` when that is None. With no
    released version the reference stays unresolved. An existing row of the same version is reused, and only an
    explicit `target_version` repins it.
    """
    if relation.name not in PINNED_RELATIONS:
        raise ValueError(f"Relation {relation.name} has no version pin.")
    _ensure_draft(version)
    with transaction.atomic():
        row = DatasetRelation.objects.filter(
            version=version, relation=relation, dataset=version.dataset, part_of=part_of
        ).first()
        if row is None:
            row = DatasetRelation.objects.create(
                version=version, relation=relation, dataset=version.dataset, part_of=part_of
            )
            target_version = target_version or latest_released_version(part_of)
        if target_version is not None:
            pin_relation(row, target_version)
    return row


def pin_relation(relation: DatasetRelation, target: Version | None) -> DatasetRelation:
    """Pins `relation` to `target`, a version of `relation.part_of`, or clears the pin with None (spec 6.4).

    A released version may pin only released versions. A released version's pins never change, so any pin change
    on it is refused by the frozen-version guard.
    """
    if relation.relation.name not in PINNED_RELATIONS:
        raise ValueError(f"Relation {relation.relation.name} has no version pin.")
    if relation.version_id is None:
        raise ValueError(f"Relation {relation.pk} is not held by a version.")
    if target is not None:
        if target.dataset_id != relation.part_of_id:
            raise ValueError(f"Version {target.pk} is not a version of dataset {relation.part_of_id}.")
        if not relation.version.draft and target.draft:
            raise ValueError(f"Released version {relation.version_id} can pin only released versions.")
    _ensure_draft(relation.version)
    relation.target_version = target
    relation.save(update_fields=["target_version"])
    return relation


def create_structure_objects(
    structure: DatasetStructure, metadata_version: Version = None, language: str | None = None
) -> Version:
    """Import the structure in one transaction, so the Manifest job of the version starts once (spec 6.5).

    The file is in `language`, the UI language by default. Its `title` and `description` cells are written in that language
    only, and the other languages keep their texts (spec 6.9).
    """
    language = language or get_language() or settings.LANGUAGE_CODE
    with transaction.atomic(), override(language):
        return _create_structure_objects(structure, metadata_version)


def _create_structure_objects(structure: DatasetStructure, metadata_version: Version = None) -> Version:
    if metadata_version is not None:
        _ensure_draft(metadata_version)
    sys_user = _get_sys_user()
    ct = ContentType.objects.get_for_model(DatasetStructure)
    if structure.file:
        Comment.objects.filter(content_type=ct, object_id=structure.pk, type=Comment.STRUCTURE_ERROR).delete()

        encoding = get_encoding(structure.file.path)
        if errors := detect_read_errors(structure.file.path, encoding):
            pass
        else:
            with open(
                structure.file.path,
                encoding=encoding,
                errors="replace",
            ) as f:
                reader = csv.DictReader(f)
                state = read(reader)
                if state.errors:
                    errors = state.errors
                else:
                    if not metadata_version:
                        metadata_version = create_draft(structure.dataset)
                    existing_structure_comments = list(
                        Comment.objects.filter(content_type=ct, object_id=structure.pk, type=Comment.STRUCTURE).only(
                            "pk", "object_id"
                        )
                    )
                    _load_comments(
                        structure.dataset,
                        state.manifest.comments,
                        structure,
                        metadata_version,
                        existing_comments=existing_structure_comments,
                    )
                    _load_prefixes(
                        structure.dataset,
                        state.manifest.prefixes,
                        structure,
                        metadata_version,
                        owner_uuid="",
                        index=_ProvisionalIndex(0),
                    )
                    _load_datasets(state, structure.dataset, metadata_version)
                    structure.dataset.update_level()
                    store_import_errors(metadata_version, [*state.ignored, *_param_owner_errors(state)])

        for error in errors:
            Comment.objects.create(
                body=error,
                user=sys_user,
                content_type=ct,
                object_id=structure.pk,
                type=Comment.STRUCTURE_ERROR,
            )
            Task.objects.create(
                title=f"Rasta klaida duomenyse: {ct}, id: {structure.pk}",
                description=f"Duomenyse {ct}, id: {structure.pk} aptikta klaida.",
                content_type=ct,
                object_id=structure.pk,
                status=Task.CREATED,
                user=sys_user,
            )

    return metadata_version


def create_or_get_uapi_format():
    format_obj, created = Format.objects.get_or_create(extension="UAPI")
    if created:
        format_obj.title = "Saugyklos API"
        format_obj.mimetype = "application/vnd.api+json"
        format_obj.save()

    return format_obj


def _load_datasets(state: struct.State, dataset: Dataset, metadata_version: Version) -> None:
    ct = ContentType.objects.get_for_model(dataset)
    header_type = ContentType.objects.get_for_model(DatasetHeader)
    # The mirror rows of the headers, removed when a header is no longer imported (waits for 35-1-15).
    existing_metadata = list(
        Metadata.objects.filter(content_type=ct, object_id=dataset.pk, metadata_version=metadata_version)
    )
    loaded_metadata = []
    loaded_headers: set[str] = set()
    has_errors = False
    _clean_errors(dataset.current_structure)
    existing_dataset_comments = list(
        Comment.objects.filter(
            content_type=ct,
            object_id=dataset.pk,
            type=Comment.STRUCTURE,
        ).only("pk", "object_id")
    )
    to_process, all_manifest_names = _get_manifest_datasets_to_import(state, dataset)
    if not to_process:
        if all_manifest_names:
            names_str = ", ".join(all_manifest_names)
            message = _(
                "Kodinis pavadinimas (%(manifest_names)s) nesutampa su rinkinio kodiniu pavadinimu %(dataset_name)s."
            ) % {"manifest_names": names_str, "dataset_name": dataset.name}
        else:
            message = _("Duomenų struktūros apraše nenurodytas duomenų rinkinio kodinis pavadinimas.")
        _create_errors([message], dataset.current_structure)
        return

    manifest_names = list({manifest.name for _, manifest in to_process if manifest.name})
    dataset_meta_uuid_by_name: dict[str, str] = {}
    if manifest_names:
        for row in VersionElement.objects.filter(
            version=metadata_version,
            element_type=header_type,
            current_id__isnull=False,
            name__in=manifest_names,
        ).only("uuid", "name"):
            dataset_meta_uuid_by_name.setdefault(row.name, row.uuid)

    # One query: names already claimed by another dataset (globally, not version-scoped).
    conflict_by_name: dict[str, VersionElement] = {}
    if manifest_names:
        for row in (
            VersionElement.objects.filter(element_type=header_type, current_id__isnull=False, name__in=manifest_names)
            .exclude(version__dataset=dataset)
            .order_by("pk")
            .only("pk", "name", "uuid")
        ):
            conflict_by_name.setdefault(row.name, row)

    # One query for the element rows of this version, by uuid.
    metadata_cache = _build_metadata_cache(dataset, metadata_version)

    for order, meta in to_process:
        if meta.name:
            metadata = conflict_by_name.get(meta.name)
        else:
            metadata = (
                VersionElement.objects.filter(element_type=header_type, current_id__isnull=False, name=meta.name)
                .exclude(version__dataset=dataset)
                .first()
            )
        if metadata:
            meta.errors.append(_(f'Duomenų išteklius "{meta.name}" jau egzistuoja.'))
        elif not meta.name.isascii():
            meta.errors.append(_(f'"{meta.name}" kodiniame pavadinime gali būti naudojamos tik lotyniškos raidės.'))
        elif any([ch.isupper() for ch in meta.name]):
            meta.errors.append(_(f'"{meta.name}" kodiniame pavadinime gali būti naudojamos tik mažosios raidės.'))
        else:
            if not meta.id and (uid := dataset_meta_uuid_by_name.get(meta.name)):
                meta.id = uid

            dataset, metadata = _create_or_update_metadata(
                dataset,
                meta,
                dataset,
                order,
                metadata_version=metadata_version,
                metadata_cache=metadata_cache,
            )
            index = _ProvisionalIndex(_enum_start_index(meta, metadata_version, dataset))
            _load_prefixes(
                dataset,
                meta.prefixes,
                dataset,
                metadata_version,
                metadata_cache=metadata_cache,
                owner_uuid=metadata.uuid,
                index=_ProvisionalIndex(header_index(metadata_version, dataset.current_structure_id)),
            )
            _load_enums(
                dataset,
                meta.enums,
                dataset,
                metadata_version,
                metadata_cache=metadata_cache,
                owner_uuid=metadata.uuid,
                index=index,
            )
            _load_comments(
                dataset,
                meta.comments,
                dataset,
                metadata_version,
                existing_comments=existing_dataset_comments,
                metadata_cache=metadata_cache,
                parent_uuid=metadata.uuid,
                parent_model=DatasetHeader,
            )
            legacy_models, legacy_props = _load_models(
                meta,
                dataset,
                metadata_version,
                metadata_cache=metadata_cache,
                owner_uuid=metadata.uuid,
                index=index,
            )
            _link_distributions(
                meta, dataset, metadata_version, metadata_cache=metadata_cache, index=index, legacy_models=legacy_models
            )
            _link_models(
                dataset,
                meta,
                metadata_version,
                metadata_cache=metadata_cache,
                legacy_models=legacy_models,
                legacy_props=legacy_props,
                index=index,
            )
            loaded_metadata.append(metadata)
            loaded_headers.add(_load_dataset_header(metadata_version, dataset, meta))

        if errors := meta.errors:
            _create_errors(errors, dataset.current_structure)
            has_errors = True

    if not has_errors:
        removed_metadata = list(set(existing_metadata) - set(loaded_metadata))
        for meta in removed_metadata:
            meta.delete()
        header_type = ContentType.objects.get_for_model(DatasetHeader)
        stale = VersionElement.objects.filter(
            version=metadata_version, element_type=header_type, current_id__isnull=False
        )
        for row in stale.exclude(uuid__in=loaded_headers):
            _remove_comment_rows(metadata_version, row.uuid, set())
            delete_element(metadata_version, row.uuid)


def _load_dataset_header(version: Version, dataset: Dataset, meta: struct.Dataset) -> str:
    """Writes the header of `version` from the manifest row `meta` (spec 6.2, 6.9).

    The given values are the manifest cells. `title` and `description` are the catalogue dataset's, not the manifest's:
    the import changes no `Dataset` field. The implied values come with the post-processing job (`record_implied`).
    Returns the uuid of the header. Its index is the structure prefixes plus one (spec 6.9, Index).
    """
    uuid_ = _metadata_uuid_key(meta.id)
    status = _get_status(meta.header.status) if meta.header.status else None
    values = {
        "name": meta.name or "",
        "uri": meta.uri or "",
        "type": meta.type or "",
        "status": status.codename if status else "",
        "access": _get_access(_parse_access(meta.access)),
        "visibility": _get_visibility(_parse_visibility(meta.header.visibility)),
        "eli": meta.header.eli,
        "level": meta.level_given,
    }
    index = header_index(version, dataset.current_structure_id)
    existing = VersionElement.objects.filter(version=version, uuid=uuid_).first()
    if existing is None:
        add_element(
            version,
            DatasetHeader,
            {**values, **_catalogue_patch(None, dataset)},
            index=index,
            element_uuid=uuid_,
        )
    else:
        header = existing.current if existing.current_id is not None else existing.previous
        row = edit_element(version, uuid_, {**values, **_catalogue_patch(header, dataset)}, index=index)
        if row.index != index:
            reorder(version, uuid_, index)
    return uuid_


def _catalogue_patch(header: DatasetHeader | None, dataset: Dataset) -> dict[str, dict[str, str]]:
    """The changes that make the header's `title` and `description` those of the catalogue dataset (spec 6.9).

    A language the catalogue gives is in the patch when its text differs. A language the header has and the catalogue does
    not is in it with "", so the edit removes it. A field with no change is left out.
    """
    patch = {}
    for name in ("title", "description"):
        current = translation_map(header, name) if header is not None else {}
        wanted = translation_map(dataset, name)
        changed = {language: text for language, text in wanted.items() if current.get(language) != text}
        changed.update(dict.fromkeys(current.keys() - wanted.keys(), ""))
        if changed:
            patch[name] = changed
    return patch


def ensure_dataset_header(version: Version) -> None:
    """Gives the draft `version` the dataset header from the catalogue, when it has none (spec 6.9, D-043).

    The given cells are empty, and the title and description are the catalogue's. The uuid is the dataset's `Metadata` row
    in `version` when there is one (the import's id, so an import finds the header), else a new uuid. No-op when the header
    exists, for example in a draft copied from a released version.
    """
    header_type = ContentType.objects.get_for_model(DatasetHeader)
    if VersionElement.objects.filter(version=version, element_type=header_type, current_id__isnull=False).exists():
        return
    dataset = version.dataset
    meta = Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk, metadata_version=version
    ).first()
    uuid_ = meta.uuid if meta else str(uuid.uuid4())
    index = header_index(version, dataset.current_structure_id)
    values = {
        "name": dataset.name,
        "uri": "",
        "type": "",
        "status": "",
        "access": "",
        "visibility": "",
        "eli": "",
        "level": None,
        **_catalogue_patch(None, dataset),
    }
    if VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        edit_element(version, uuid_, values, index=index)  # a deleted header is restored
    else:
        add_element(version, DatasetHeader, values, index=index, element_uuid=uuid_)


def sync_draft_headers(dataset: Dataset, dataset_name: str) -> None:
    """Writes the catalogue name, title and description of `dataset` to the header of each of its drafts (spec 6.9).

    A draft shows the catalogue's values, so a catalogue edit reaches it at once. A draft with no header gets one (D-047).
    A published version keeps its own.
    """
    for draft in Version.objects.filter(dataset=dataset, status=VersionStatus.DRAFT):
        ensure_dataset_header(draft)
    header_type = ContentType.objects.get_for_model(DatasetHeader)
    rows = VersionElement.objects.filter(
        version__dataset=dataset,
        version__status=VersionStatus.DRAFT,
        element_type=header_type,
        current_id__isnull=False,
    ).select_related("version")
    for row in rows:
        values: dict[str, Any] = _catalogue_patch(row.current, dataset)
        if row.current.name != dataset_name:
            values["name"] = dataset_name
        if values:
            edit_element(row.version, row.uuid, values)


def sync_distribution_element(version: Version, uuid_: str, values: dict) -> None:
    """Writes the resource row `uuid_` of `version` from the form values after the resource form changed them (spec 6.9).

    `values` holds `name`, `access` (the codename), `level_given`, `title` and `description`. The import writes the row; the
    form edit follows it. A version that is not a draft, and a distribution with no row, keep what they have.
    """
    if version is None or not version.is_draft():
        return
    row = VersionElement.objects.filter(
        version=version,
        element_type=ContentType.objects.get_for_model(DistributionElement),
        uuid=uuid_,
        current_id__isnull=False,
    ).first()
    if row is None:
        return
    language = get_language() or settings.LANGUAGE_CODE
    edit_element(
        version,
        uuid_,
        {
            "name": values.get("name") or "",
            "access": values.get("access") or "",
            "level_given": values.get("level_given"),
            "title": {language: values.get("title") or ""},
            "description": {language: values.get("description") or ""},
        },
    )


def check_distribution_name(version: Version, name: str, uuid_: str) -> None:
    """Refuses the resource name `name` for the row `uuid_` when another current row of the draft `version` has it (D-049).

    A blank name counts as a name (spec 6.2). A version that is not a draft is not checked: its rows are not written.
    """
    if not version.is_draft():
        return
    taken = VersionElement.objects.filter(
        version=version,
        element_type=ContentType.objects.get_for_model(DistributionElement),
        current_id__isnull=False,
        name=name,
    ).exclude(uuid=uuid_)
    if taken.exists():
        if name:
            raise ValidationError(_("Šiame projekte jau yra pateiktis tokiu pavadinimu."))
        raise ValidationError(
            _("Šiame projekte jau yra pateiktis be pavadinimo. Pirmiausia suteikite pateiktims pavadinimus.")
        )


def write_distribution_element(version: Version, distribution: DatasetDistribution, uuid_: str) -> None:
    """Writes the resource row `uuid_` of the draft `version` from the distribution's own fields (spec 6.2, 6.9).

    The values are those its `Metadata` row gets: name, access, level, title and description. A row of the draft is edited,
    a missing one is added. A version that is not a draft keeps what it has.
    """
    if not version.is_draft():
        return
    language = get_language() or settings.LANGUAGE_CODE
    values = {
        "name": distribution.name or "",
        "access": _get_access(distribution.access),
        "level_given": distribution.level,
        "title": {language: distribution.title or ""},
        "description": {language: distribution.description or ""},
    }
    if VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        edit_element(version, uuid_, values, index=end_index(version))  # a deleted row is restored at the end (D-050)
    else:
        add_element(version, DistributionElement, values, element_uuid=uuid_)


def end_index(version: Version) -> int:
    """One more than the highest index of the current rows of the draft `version` (1 when none, D-050)."""
    top = VersionElement.objects.filter(version=version, current_id__isnull=False).aggregate(top=Max("index"))["top"]
    return (top or 0) + 1


def delete_distribution_element(version: Version | None, uuid_: str) -> None:
    """Removes the resource row `uuid_` from the draft `version`, when it has one (spec 6.3, 6.9).

    A version that is not a draft keeps its row, as it keeps every element.
    """
    if version is None or not version.is_draft() or not uuid_:
        return
    if VersionElement.objects.filter(version=version, uuid=uuid_, current_id__isnull=False).exists():
        delete_element(version, uuid_)


def _get_manifest_datasets_to_process(state: struct.State, dataset: Dataset) -> list[tuple[int, struct.Dataset]]:
    """
    Get manifest datasets to process, accounting for dependency exports.

    - Export with dependencies: dependent datasets appear first, main dataset is last.
    - First import: dataset.name may be empty/generic, so can't match by name.
    - Re-import: dataset.name matches the CSV name.

    Process dataset if:
    1. Name matches dataset.name (re-import case), OR
    2. Is the last dataset (first import OR main dataset in export with dependencies).

    This automatically skips dependency datasets since they:
    - Don't match dataset.name (different datasets).
    - Are not last (main dataset is always last in export).
    """
    datasets = list(state.manifest.datasets.values())
    result: list[tuple[int, struct.Dataset]] = []
    for order, meta in enumerate(datasets, 1):
        is_last = order == len(datasets)
        if meta.name == dataset.name or is_last:
            result.append((order, meta))
    return result


def _get_manifest_datasets_to_import(
    state: struct.State, dataset: Dataset
) -> tuple[list[tuple[int, struct.Dataset]], list[str]]:
    """
    Get manifest datasets to import.

    Requires an exact name match with dataset.name.
    Also returns all manifest dataset names for error reporting.
    """
    datasets = list(state.manifest.datasets.values())
    result: list[tuple[int, struct.Dataset]] = []
    all_manifest_names: list[str] = [meta.name for meta in datasets if meta.name]
    for order, meta in enumerate(datasets, 1):
        if meta.name == dataset.name:
            result.append((order, meta))
    return result, all_manifest_names


def _load_prefixes(
    dataset: Dataset,
    prefixes: Dict[str, struct.Prefix],
    obj: models.Model,
    metadata_version: Version,
    metadata_cache: MetadataCache = None,
    *,
    owner_uuid: str,
    index: _ProvisionalIndex,
) -> None:
    """Writes the prefixes of `obj`: the legacy rows and the `PrefixElement` rows (spec 6.2, task 32).

    `owner_uuid` is the uuid of the dataset header the prefixes are in, or "" for the structure's (manifest) prefixes.
    """
    ct = ContentType.objects.get_for_model(obj)
    loaded_prefixes = []
    loaded_element_uuids: set[str] = set()

    incoming_names = [prefix.name for prefix in prefixes.values() if not prefix.errors]
    uuid_by_name: dict[str, str] = {}
    if incoming_names:
        uuid_by_name = _current_uuids(
            metadata_version,
            PrefixElement,
            PrefixElement.objects.filter(owner_uuid=owner_uuid, name__in=incoming_names),
            lambda prefix: prefix.name,
        )
    local_cache: MetadataCache = (
        metadata_cache if metadata_cache is not None else _build_metadata_cache(dataset, metadata_version)
    )

    for order, meta in enumerate(prefixes.values(), 1):
        if meta.errors:
            if isinstance(obj, Dataset):
                _create_errors(meta.errors, obj.current_structure)
            else:
                _create_errors(meta.errors, obj)
        else:
            if not meta.id and (uuid_ := uuid_by_name.get(meta.name)):
                meta.id = uuid_

            prefix = Prefix(
                name=meta.name, uri=meta.uri, content_type=ct, object_id=obj.pk, metadata_version=metadata_version
            )
            prefix, metadata = _create_or_update_metadata(
                dataset, meta, prefix, order, metadata_version=metadata_version, metadata_cache=local_cache
            )
            loaded_prefixes.append(prefix)
            # A prefix with no name has no element: the document cannot name it (spec 6.5).
            if (meta.name or "").strip():
                loaded_element_uuids.add(
                    _load_prefix_element(metadata_version, meta, metadata.uuid, owner_uuid, index.take())
                )

    loaded_names = [prefix.name for prefix in loaded_prefixes]
    Prefix.objects.filter(content_type=ct, object_id=obj.pk, metadata_version=metadata_version).exclude(
        name__in=loaded_names
    ).delete()
    _remove_prefix_rows(metadata_version, owner_uuid, loaded_element_uuids)


def _load_prefix_element(version: Version, meta: struct.Prefix, uuid_: str, owner_uuid: str, index: int) -> str:
    """Writes the prefix row of `version` from the manifest row `meta`, with its content (spec 6.2, task 32).

    The text goes in the language the import runs in, as `_load_model_element`. Returns the uuid of the row.
    """
    language = get_language() or settings.LANGUAGE_CODE
    status = _get_status(meta.status)
    values = {
        "name": meta.name or "",
        "uri": meta.uri or "",
        "owner_uuid": owner_uuid,
        "ref": meta.ref or "",
        "source": meta.source or "",
        "status": status.codename if status else "",
        "level_given": meta.level_given,
        "title": {language: meta.title or ""},
        "description": {language: meta.description or ""},
    }
    if not VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        add_element(version, PrefixElement, values, index=index, element_uuid=uuid_)
    else:
        row = edit_element(version, uuid_, values, index=index)
        if row.index != index:
            reorder(version, uuid_, index)
    return uuid_


def _remove_prefix_rows(version: Version, owner_uuid: str, loaded: set[str]) -> None:
    """Removes the prefix rows of `owner_uuid` in `version` that the import no longer has (spec 6.2)."""
    for row in _current_rows(version, PrefixElement, PrefixElement.objects.filter(owner_uuid=owner_uuid)):
        if row.uuid not in loaded:
            delete_element(version, row.uuid)


def _load_enums(
    dataset: Dataset,
    enums: Dict[str, List[struct.Enum]],
    obj: Union[Dataset, Property],
    metadata_version: Version,
    metadata_cache: MetadataCache = None,
    *,
    owner_uuid: str,
    index: _ProvisionalIndex,
) -> None:
    """Writes the enum lists and items of `obj` (a dataset or a property): the legacy rows and the `EnumElement` and
    `EnumItemElement` rows (spec 6.2, task 29). `owner_uuid` is the uuid of `obj` in the version."""
    ct = ContentType.objects.get_for_model(obj)
    # The legacy list rows are the FK holders of their items: a write handle, read once (spec 6.9, D-020). Not an identity.
    existing_enum_map = {
        enum.name: enum
        for enum in Enum.objects.filter(content_type=ct, object_id=obj.pk, metadata_version=metadata_version)
    }

    loaded_enum_names: list[str] = []
    loaded_legacy_item_pks: list[int] = []
    loaded_list_uuids: set[str] = set()
    loaded_item_uuids: set[str] = set()

    for name, enum_items in enums.items():
        if isinstance(obj, Property) and name:
            _create_errors(
                [
                    _(
                        'Reikšmių sąrašas "{0}" negali turėti pavadinimo (ref), kai yra deklaruojamas savybės dimensijoje.'
                    ).format(name)
                ],
                obj,
            )
            enum_name = ""
        else:
            enum_name = name

        enum = existing_enum_map.get(enum_name)
        if not enum:
            enum = Enum.objects.create(
                name=enum_name, content_type=ct, object_id=obj.pk, metadata_version=metadata_version
            )

        list_uuid = enum_uuid(owner_uuid, enum_name)
        loaded_list_uuids.add(_load_enum_element(metadata_version, enum_name, owner_uuid, list_uuid, index.take()))

        local_cache = metadata_cache if metadata_cache is not None else _build_metadata_cache(dataset, metadata_version)
        uuid_by_item = _current_uuids(
            metadata_version,
            EnumItemElement,
            EnumItemElement.objects.filter(enum_uuid=list_uuid),
            lambda item: (item.name, item.prepare, item.source),
        )

        for order, meta in enumerate(enum_items, 1):
            if meta.errors:
                if isinstance(obj, Dataset):
                    _create_errors(meta.errors, obj.current_structure)
                else:
                    _create_errors(meta.errors, obj)
            else:
                if not meta.id and (uuid_ := uuid_by_item.get((meta.name, meta.prepare, meta.source))):
                    meta.id = uuid_

                enum_item = EnumItem(enum=enum, metadata_version=metadata_version)
                enum_item, metadata = _create_or_update_metadata(
                    dataset, meta, enum_item, order, metadata_version=metadata_version, metadata_cache=local_cache
                )
                if enum_item.pk:
                    loaded_legacy_item_pks.append(enum_item.pk)
                loaded_item_uuids.add(
                    _load_enum_item_element(metadata_version, meta, metadata.uuid, list_uuid, index.take())
                )

        loaded_enum_names.append(enum_name)

    # The legacy items and lists that the import no longer has: one delete each. A removed list takes its items with it.
    EnumItem.objects.filter(
        enum__content_type=ct, enum__object_id=obj.pk, enum__metadata_version=metadata_version
    ).exclude(pk__in=loaded_legacy_item_pks).delete()
    Enum.objects.filter(content_type=ct, object_id=obj.pk, metadata_version=metadata_version).exclude(
        name__in=loaded_enum_names
    ).delete()
    _remove_enum_rows(metadata_version, owner_uuid, loaded_list_uuids, loaded_item_uuids)


def _load_params(
    dataset: Dataset,
    params: Dict[str, List[struct.Param]],
    obj: Union[Dataset, Model, DatasetDistribution],
    metadata_version: Version,
    metadata_cache: MetadataCache = None,
    *,
    owner_uuid: str,
    index: _ProvisionalIndex,
):
    """Writes the params of `obj`: the legacy rows and the `ParamElement` and `ParamItemElement` rows (spec 6.2, task 30).

    `owner_uuid` is the uuid of `obj` in the version. A param gets a row only when one of its items is written.
    """
    ct = ContentType.objects.get_for_model(obj)
    # The legacy param rows are the FK holders of their items: a write handle, read once (spec 6.9, D-020). Not an identity.
    existing_param_map = {
        p.name: p for p in Param.objects.filter(content_type=ct, object_id=obj.pk, metadata_version=metadata_version)
    }

    loaded_param_names: list[str] = []
    loaded_legacy_item_pks: list[int] = []
    loaded_param_uuids: set[str] = set()
    loaded_item_uuids: set[str] = set()

    for name, param_items in params.items():
        param = existing_param_map.get(name)
        if not param:
            param = Param.objects.create(
                name=name, content_type=ct, object_id=obj.pk, metadata_version=metadata_version
            )

        element_uuid = param_uuid(owner_uuid, name)
        if any(not meta.errors for meta in param_items):
            loaded_param_uuids.add(_load_param_element(metadata_version, name, owner_uuid, element_uuid, index.take()))

        local_cache = metadata_cache if metadata_cache is not None else _build_metadata_cache(dataset, metadata_version)
        uuid_by_item = _current_uuids(
            metadata_version,
            ParamItemElement,
            ParamItemElement.objects.filter(param_uuid=element_uuid),
            lambda item: (item.name, item.prepare),
        )

        for order, meta in enumerate(param_items, 1):
            if meta.errors:
                if isinstance(obj, Dataset):
                    _create_errors(meta.errors, obj.current_structure)
                else:
                    _create_errors(meta.errors, obj)
            else:
                if not meta.id and (uuid_ := uuid_by_item.get((meta.name, meta.prepare))):
                    meta.id = uuid_

                param_item = ParamItem(param=param, metadata_version=metadata_version)
                param_item, metadata = _create_or_update_metadata(
                    dataset, meta, param_item, order, metadata_version=metadata_version, metadata_cache=local_cache
                )
                if param_item.pk:
                    loaded_legacy_item_pks.append(param_item.pk)
                loaded_item_uuids.add(
                    _load_param_item_element(metadata_version, meta, metadata.uuid, element_uuid, index.take())
                )

        loaded_param_names.append(name)

    # The legacy items and params that the import no longer has: one delete each. A removed param takes its items with it.
    ParamItem.objects.filter(
        param__content_type=ct, param__object_id=obj.pk, param__metadata_version=metadata_version
    ).exclude(pk__in=loaded_legacy_item_pks).delete()
    Param.objects.filter(content_type=ct, object_id=obj.pk, metadata_version=metadata_version).exclude(
        name__in=loaded_param_names
    ).delete()
    _remove_param_rows(metadata_version, owner_uuid, loaded_param_uuids, loaded_item_uuids)


def _load_models(
    meta_dataset: struct.Dataset,
    dataset: Dataset,
    metadata_version: Version,
    metadata_cache: MetadataCache | None = None,
    *,
    owner_uuid: str,
    index: _ProvisionalIndex,
) -> tuple[dict[str, int], dict[str, int]]:
    """Writes the models of `metadata_version`. `owner_uuid` is the uuid of the dataset header (spec 6.2).

    Returns the legacy pks of the models and of the properties written, by element uuid (D-022).
    """
    local_cache: MetadataCache = (
        metadata_cache if metadata_cache is not None else _build_metadata_cache(dataset, metadata_version)
    )
    # The uuid of a model without an id cell is the uuid of the model row of the same name (spec 6.2).
    uuid_by_name = _current_uuids(metadata_version, ModelElement, ModelElement.objects.all(), lambda model: model.name)

    loaded_models = []
    loaded_model_uuids: set[str] = set()
    loaded_property_uuids: set[str] = set()
    legacy_models: dict[str, int] = {}
    legacy_props: dict[str, int] = {}
    # Provisional indexes in reader order, after the header; `render_manifest` sets the document index (spec 6.5). The
    # properties follow the models, each model's properties in their reader order.
    first_index = header_index(metadata_version, dataset.current_structure_id)
    property_index = first_index + len(meta_dataset.models)

    for order, meta in enumerate(meta_dataset.models.values(), 1):
        properties_index = property_index
        property_index += len(meta.properties)
        if meta.errors:
            _create_errors(meta.errors, dataset.current_structure)
        else:
            if not meta.id and (uuid_ := uuid_by_name.get(meta.name)):
                meta.id = uuid_

            model = Model(dataset=dataset, metadata_version=metadata_version)
            model, metadata = _create_or_update_metadata(
                dataset, meta, model, order, metadata_version=metadata_version, metadata_cache=local_cache
            )
            model_uuid = _load_model_element(metadata_version, meta, metadata.uuid, first_index + order)
            loaded_model_uuids.add(model_uuid)
            legacy_models[model_uuid] = model.pk
            _check_uri(meta, meta.uri, metadata_version, owner_uuid)
            _clean_errors(model)
            _load_comments(
                dataset,
                meta.comments,
                model,
                metadata_version,
                metadata_cache=local_cache,
                parent_uuid=metadata.uuid,
                parent_model=ModelElement,
                index=index,
            )
            _load_scopes(
                dataset,
                meta.scopes,
                model,
                metadata_version,
                metadata_cache=local_cache,
                model_uuid=metadata.uuid,
                index=index,
            )
            loaded_props = _load_properties(
                dataset,
                meta,
                model,
                metadata_version,
                metadata_cache=local_cache,
                model_uuid=metadata.uuid,
                owner_uuid=owner_uuid,
                first_index=properties_index,
                index=index,
            )
            legacy_props.update(loaded_props)
            loaded_property_uuids.update(loaded_props)
            loaded_models.append(model)
            _create_errors(meta.errors, model)

    # The legacy models the import no longer has: one delete, with no read (D-020). Their rows go with them.
    Model.objects.filter(dataset=dataset, metadata_version=metadata_version).exclude(
        pk__in=[model.pk for model in loaded_models]
    ).delete()
    stale = VersionElement.objects.filter(
        version=metadata_version,
        element_type=ContentType.objects.get_for_model(ModelElement),
        current_id__isnull=False,
    ).exclude(uuid__in=loaded_model_uuids)
    for row in list(stale):
        _remove_param_rows(metadata_version, row.uuid, set(), set())
        _remove_base_rows(metadata_version, row.uuid)
        _remove_scope_rows(metadata_version, row.uuid, set())
        _remove_comment_rows(metadata_version, row.uuid, set())
        delete_element(metadata_version, row.uuid)
    # A property of a model that is gone, or no longer in the import, is removed with it, and so are its enums (spec 6.2).
    stale = VersionElement.objects.filter(
        version=metadata_version,
        element_type=ContentType.objects.get_for_model(PropertyElement),
        current_id__isnull=False,
    ).exclude(uuid__in=loaded_property_uuids)
    for row in list(stale):
        _remove_enum_rows(metadata_version, row.uuid, set(), set())
        _remove_comment_rows(metadata_version, row.uuid, set())
        delete_element(metadata_version, row.uuid)
    return legacy_models, legacy_props


def _load_model_element(version: Version, meta: struct.Model, uuid_: str, index: int) -> str:
    """Writes the model row of `version` from the manifest row `meta`, as the import stores it (spec 6.2, 6.9).

    The text goes in the language the import runs in. A text of another language is not changed. `status` is the default
    when no status is given, as the legacy rows do, so the export writes the same value. Returns the uuid of the row.
    """
    language = get_language() or settings.LANGUAGE_CODE
    status = _get_status(meta.status)
    values = {
        "name": meta.name or "",
        "uri": meta.uri or "",
        "type": meta.type or "",
        "ref": meta.ref or "",
        "source": meta.source or "",
        "prepare": meta.prepare or "",
        "level_given": meta.level_given,
        "status": status.codename if status else "",
        "access": _get_access(_parse_access(meta.access)),
        "visibility": _get_visibility(_parse_visibility(meta.visibility)),
        "eli": meta.eli or "",
        "title": {language: meta.title or ""},
        "description": {language: meta.description or ""},
    }
    if not VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        add_element(version, ModelElement, values, index=index, element_uuid=uuid_)
    else:
        row = edit_element(version, uuid_, values, index=index)
        if row.index != index:
            reorder(version, uuid_, index)
    return uuid_


def _load_scopes(
    dataset: Dataset,
    scopes: List[struct.Scope],
    model: Model,
    metadata_version: Version,
    metadata_cache: MetadataCache = None,
    *,
    model_uuid: str,
    index: _ProvisionalIndex,
) -> None:
    """Writes the scopes of `model`: the legacy rows and the `ModelScopeElement` rows (spec 6.2, task 33).

    `model_uuid` is the uuid of the model in the version. The scope rows the import no longer has are removed, also when
    it has no scope at all.
    """
    if not scopes:
        _remove_scope_rows(metadata_version, model_uuid, set())
        return

    local_cache: MetadataCache = (
        metadata_cache if metadata_cache is not None else _build_metadata_cache(dataset, metadata_version)
    )
    uuid_by_ref = _current_uuids(
        metadata_version,
        ModelScopeElement,
        ModelScopeElement.objects.filter(model_uuid=model_uuid),
        lambda scope: scope.ref,
    )

    loaded_scopes = []
    loaded_element_uuids: set[str] = set()

    for order, meta in enumerate(scopes, 1):
        if not meta.id and meta.ref and (uuid_ := uuid_by_ref.get(meta.ref)):
            meta.id = uuid_

        scope_obj = ModelScope(model=model, metadata_version=metadata_version)
        scope_obj, metadata = _create_or_update_metadata(
            dataset, meta, scope_obj, order, metadata_version=metadata_version, metadata_cache=local_cache
        )
        loaded_scopes.append(scope_obj)
        # A scope with no ref has no element: the document cannot name it (spec 6.5).
        if (meta.ref or "").strip():
            loaded_element_uuids.add(
                _load_scope_element(metadata_version, meta, metadata.uuid, model_uuid, index.take())
            )

    ModelScope.objects.filter(model=model, metadata_version=metadata_version).exclude(
        pk__in=[scope.pk for scope in loaded_scopes if scope.pk]
    ).delete()
    _remove_scope_rows(metadata_version, model_uuid, loaded_element_uuids)


def _load_scope_element(version: Version, meta: struct.Scope, uuid_: str, model_uuid: str, index: int) -> str:
    """Writes the scope row of `version` from the manifest row `meta`, with the content `Metadata` holds (spec 6.2, 6.9).

    The text goes in the language the import runs in, as `_load_model_element`. Returns the uuid of the row.
    """
    language = get_language() or settings.LANGUAGE_CODE
    values = {
        "name": meta.name or "",
        "uri": meta.uri or "",
        "model_uuid": model_uuid,
        "level_given": meta.level_given,
        "ref": meta.ref or "",
        "prepare": meta.prepare or "",
        "access": _get_access(_parse_access(meta.access)),
        "title": {language: meta.title or ""},
        "description": {language: meta.description or ""},
    }
    if not VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        add_element(version, ModelScopeElement, values, index=index, element_uuid=uuid_)
    else:
        row = edit_element(version, uuid_, values, index=index)
        if row.index != index:
            reorder(version, uuid_, index)
    return uuid_


def _remove_scope_rows(version: Version, model_uuid: str, loaded: set[str]) -> None:
    """Removes the scope rows of `model_uuid` in `version` that the import no longer has (spec 6.2).

    With no loaded uuids, every scope of the model is removed, as when the model itself is removed.
    """
    for row in _current_rows(version, ModelScopeElement, ModelScopeElement.objects.filter(model_uuid=model_uuid)):
        if row.uuid not in loaded:
            delete_element(version, row.uuid)


def _load_properties(
    dataset: Dataset,
    model_meta: struct.Model,
    model: Model,
    metadata_version: Version,
    metadata_cache: MetadataCache = None,
    *,
    model_uuid: str,
    owner_uuid: str,
    first_index: int,
    index: _ProvisionalIndex,
) -> dict[str, int]:
    """Writes the properties of a model: the `Property` row and the `PropertyElement` row (spec 6.2, task 28).

    Returns the legacy pk of each property row written, by element uuid (D-022).
    """
    local_cache: MetadataCache = (
        metadata_cache if metadata_cache is not None else _build_metadata_cache(dataset, metadata_version)
    )
    # A property without an id cell takes the uuid of the row of the same name in the model (spec 6.2).
    uuid_by_name = _current_uuids(
        metadata_version,
        PropertyElement,
        PropertyElement.objects.filter(model_uuid=model_uuid),
        lambda prop: prop.name,
    )

    loaded_props = []
    loaded_uuids: dict[str, int] = {}

    for order, meta in enumerate(model_meta.properties.values(), 1):
        if meta.errors:
            _create_errors(meta.errors, model)
        else:
            if not meta.id and (uuid_ := uuid_by_name.get(meta.name)):
                meta.id = uuid_

            prop = Property(model=model, metadata_version=metadata_version)
            prop, metadata = _create_or_update_metadata(
                dataset, meta, prop, order, metadata_version=metadata_version, metadata_cache=local_cache
            )
            _check_uri(meta, metadata.uri, metadata_version, owner_uuid)
            _clean_errors(prop)
            _load_comments(
                dataset,
                meta.comments,
                prop,
                metadata_version,
                metadata_cache=local_cache,
                parent_uuid=metadata.uuid,
                parent_model=PropertyElement,
                index=index,
            )
            property_uuid = _load_property_element(
                metadata_version, meta, metadata.uuid, model_uuid, first_index + order
            )
            loaded_uuids[property_uuid] = prop.pk
            _load_enums(
                dataset,
                meta.enums,
                prop,
                metadata_version,
                metadata_cache=local_cache,
                owner_uuid=metadata.uuid,
                index=index,
            )
            loaded_props.append(prop)
            _create_errors(meta.errors, prop)

    # The legacy properties of the model that the import no longer has: one delete, with no read (D-020).
    Property.objects.filter(model=model, given=True, metadata_version=metadata_version).exclude(
        pk__in=[prop.pk for prop in loaded_props]
    ).delete()
    return loaded_uuids


def _load_property_element(version: Version, meta: struct.Property, uuid_: str, model_uuid: str, index: int) -> str:
    """Writes the property row of `version` from the manifest row `meta`, as the import stores it (spec 6.2, 6.9).

    The text goes in the language the import runs in, as `_load_model_element`. `required` and `unique` are the flags of
    the `type` cell. Returns the uuid of the row.
    """
    language = get_language() or settings.LANGUAGE_CODE
    status = _get_status(meta.status)
    values = {
        "name": meta.name or "",
        "uri": meta.uri or "",
        "model_uuid": model_uuid,
        "type": meta.type or "",
        "type_args": ", ".join(meta.type_args) if meta.type_args else "",
        "required": bool(meta.required),
        "unique": bool(meta.unique),
        "ref": meta.ref or "",
        "source": meta.source or "",
        "prepare": meta.prepare or "",
        "level_given": meta.level_given,
        "status": status.codename if status else "",
        "access": _get_access(_parse_access(meta.access)),
        "visibility": _get_visibility(_parse_visibility(meta.visibility)),
        "eli": meta.eli or "",
        "title": {language: meta.title or ""},
        "description": {language: meta.description or ""},
    }
    if not VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        add_element(version, PropertyElement, values, index=index, element_uuid=uuid_)
    else:
        row = edit_element(version, uuid_, values, index=index)
        if row.index != index:
            reorder(version, uuid_, index)
    return uuid_


def _load_enum_element(version: Version, name: str, owner_uuid: str, uuid_: str, index: int) -> str:
    """Writes the enum list of `version` (spec 6.2, task 29). Its content is `name`, and `owner_uuid` links it to its property
    or dataset header. The index is provisional: a list is not a row of the document, so `render_manifest` sets it to null.
    Returns the uuid of the list.
    """
    values = {"name": name, "owner_uuid": owner_uuid}
    if not VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        add_element(version, EnumElement, values, index=index, element_uuid=uuid_)
    else:
        edit_element(version, uuid_, values, index=index)
    return uuid_


def _load_enum_item_element(version: Version, meta: struct.Enum, uuid_: str, list_uuid: str, index: int) -> str:
    """Writes the enum item row of `version` from the manifest row `meta`, with its content (spec 6.2, task
    29). `list_uuid` is the parent link. Returns the uuid of the row.
    """
    language = get_language() or settings.LANGUAGE_CODE
    status = _get_status(meta.status)
    values = {
        "name": meta.name or "",
        "uri": meta.uri or "",
        "enum_uuid": list_uuid,
        "ref": meta.ref or "",
        "source": meta.source or "",
        "prepare": meta.prepare or "",
        "level_given": meta.level_given,
        "status": status.codename if status else "",
        "access": _get_access(_parse_access(meta.access)),
        "visibility": _get_visibility(_parse_visibility(meta.visibility)),
        "eli": meta.eli or "",
        "title": {language: meta.title or ""},
        "description": {language: meta.description or ""},
    }
    if not VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        add_element(version, EnumItemElement, values, index=index, element_uuid=uuid_)
    else:
        row = edit_element(version, uuid_, values, index=index)
        if row.index != index:
            reorder(version, uuid_, index)
    return uuid_


def _load_param_element(version: Version, name: str, owner_uuid: str, uuid_: str, index: int) -> str:
    """Writes the param row of `version` (spec 6.2, task 30). Its content is `name`, and `owner_uuid` links it to its
    dataset, model or resource. The index is provisional: a param is not a row of the document, so `render_manifest` sets
    it to null. Returns the uuid of the param.
    """
    values = {"name": name, "owner_uuid": owner_uuid}
    if not VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        add_element(version, ParamElement, values, index=index, element_uuid=uuid_)
    else:
        edit_element(version, uuid_, values, index=index)
    return uuid_


def _load_param_item_element(version: Version, meta: struct.Param, uuid_: str, param_uuid_: str, index: int) -> str:
    """Writes the param item row of `version` from the manifest row `meta`, with its content (spec 6.2,
    task 30). `param_uuid_` is the parent link. Returns the uuid of the row.
    """
    language = get_language() or settings.LANGUAGE_CODE
    status = _get_status(meta.status)
    values = {
        "name": meta.name or "",
        "uri": meta.uri or "",
        "param_uuid": param_uuid_,
        "ref": meta.ref or "",
        "source": meta.source or "",
        "prepare": meta.prepare or "",
        "level_given": meta.level_given,
        "count": meta.count,
        "status": status.codename if status else "",
        "access": _get_access(_parse_access(meta.access)),
        "visibility": _get_visibility(_parse_visibility(meta.visibility)),
        "eli": meta.eli or "",
        "title": {language: meta.title or ""},
        "description": {language: meta.description or ""},
    }
    if not VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        add_element(version, ParamItemElement, values, index=index, element_uuid=uuid_)
    else:
        row = edit_element(version, uuid_, values, index=index)
        if row.index != index:
            reorder(version, uuid_, index)
    return uuid_


def param_line_values(
    prepares: Sequence[str], *, source: str = "", title: str = "", description: str = ""
) -> list[dict[str, Any]]:
    """The values of the lines of a param, one formula per line (spec 6.9, task 35-1-02f transitional save).

    The form has one source, title and description for the param, so they go to the first line only; the other lines
    keep theirs when they are saved again.
    """
    language = get_language() or settings.LANGUAGE_CODE
    first = {
        "prepare": prepares[0],
        "source": source,
        "title": {language: title},
        "description": {language: description},
    }
    return [first, *({"prepare": prepare} for prepare in prepares[1:])]


def write_param(
    version: Version,
    owner_uuid: str,
    name: str,
    lines: Sequence[Mapping[str, Any]],
    *,
    param: str | None = None,
) -> str:
    """Writes the param `name` of the owner `owner_uuid` to the draft `version`, with one `ParamItemElement` per line (spec 6.9).

    `lines` are the values of the lines, in order (`param_line_values`). The line at a position keeps its uuid and its
    values that `lines` does not give. New lines are added last, and lines beyond `lines` are deleted. `param` is the uuid
    of the param before the write: when the name changes, the param moves to the uuid of the new name with its lines.
    Returns the uuid of the param.
    """
    _ensure_draft(version)
    new_uuid = param_uuid(owner_uuid, name)
    with transaction.atomic():
        _load_param_element(version, name, owner_uuid, new_uuid, 0)  # the index of a param is provisional (spec 6.2)
        if param is not None and param != new_uuid:
            for row in param_line_rows(version, param):
                edit_element(version, row.uuid, {"param_uuid": new_uuid, "name": name, "ref": name})
            delete_element(version, param)
        rows = param_line_rows(version, new_uuid)
        for position, values in enumerate(lines):
            values = {**values, "name": name, "ref": name, "param_uuid": new_uuid}
            if position < len(rows):
                edit_element(version, rows[position].uuid, values)
            else:
                add_element(version, ParamItemElement, values, element_uuid=str(uuid.uuid4()))
        for row in rows[len(lines) :]:
            delete_element(version, row.uuid)
    return new_uuid


def delete_param(version: Version, param: str) -> None:
    """Deletes the param `param` and its lines from the draft `version` (spec 6.9)."""
    _ensure_draft(version)
    with transaction.atomic():
        for row in param_line_rows(version, param):
            delete_element(version, row.uuid)
        delete_element(version, param)


def _remove_param_rows(version: Version, owner_uuid: str, loaded_params: set[str], loaded_items: set[str]) -> None:
    """Removes the params of `owner_uuid` in `version`, and their items, that the import no longer has (spec 6.2).

    With no loaded uuids, every param of the owner is removed, as when the owner itself is removed.
    """
    params = _current_rows(version, ParamElement, ParamElement.objects.filter(owner_uuid=owner_uuid))
    items = _current_rows(
        version, ParamItemElement, ParamItemElement.objects.filter(param_uuid__in=[r.uuid for r in params])
    )
    for row in items:
        if row.uuid not in loaded_items:
            delete_element(version, row.uuid)
    for row in params:
        if row.uuid not in loaded_params:
            delete_element(version, row.uuid)


def _remove_enum_rows(version: Version, owner_uuid: str, loaded_lists: set[str], loaded_items: set[str]) -> None:
    """Removes the enum lists of `owner_uuid` in `version`, and their items, that the import no longer has (spec 6.2).

    With no loaded uuids, every enum of the owner is removed, as when the owner itself is removed.
    """
    lists = _current_rows(version, EnumElement, EnumElement.objects.filter(owner_uuid=owner_uuid))
    items = _current_rows(
        version, EnumItemElement, EnumItemElement.objects.filter(enum_uuid__in=[r.uuid for r in lists])
    )
    for row in items:
        if row.uuid not in loaded_items:
            delete_element(version, row.uuid)
    for row in lists:
        if row.uuid not in loaded_lists:
            delete_element(version, row.uuid)


def _current_rows(version: Version, model: type[models.Model], elements: QuerySet) -> list[VersionElement]:
    """The rows of `version` whose current variation is one of `elements`, in index order (spec 6.2)."""
    return list(
        VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(model),
            current_id__in=elements.values("pk"),
        ).order_by(F("index").asc(nulls_last=True), "pk")
    )


def _current_uuids(
    version: Version, model: type[models.Model], elements: QuerySet, key: Callable[[models.Model], Any]
) -> dict[Any, str]:
    """The uuid of each current row of `elements` in `version`, by `key` of its content (spec 6.2). The first row wins."""
    rows = _current_rows(version, model, elements)
    children = model.objects.in_bulk([row.current_id for row in rows])
    uuids: dict[Any, str] = {}
    for row in rows:
        if row.current_id in children:
            uuids.setdefault(key(children[row.current_id]), row.uuid)
    return uuids


def _load_comments(
    dataset: Dataset,
    comments: List[struct.Comment],
    obj: models.Model,
    metadata_version: Version,
    existing_comments: list[Comment] | None = None,
    metadata_cache: MetadataCache = None,
    *,
    parent_uuid: str = "",
    parent_model: type[models.Model] | None = None,
    index: _ProvisionalIndex | None = None,
) -> None:
    """Writes the comments of `obj`: the `Comment` rows (legacy writes) and the `StructureComment` rows (spec 6.2).

    `parent_uuid` and `parent_model` are the element the comments are under. A dataset or manifest comment is not a row
    of the document (spec 6.9), so it has no `index`.
    """
    ct = ContentType.objects.get_for_model(obj)
    sys_user = _get_sys_user()

    if existing_comments is None:
        existing_comments = list(Comment.objects.filter(content_type=ct, object_id=obj.pk, type=Comment.STRUCTURE))

    existing_comment_ids = {comment.pk for comment in existing_comments if comment.pk}

    # The element rows come from `_load_datasets`. A comment is written with no id, so its lookup is never reached.
    local_cache: MetadataCache = metadata_cache if metadata_cache is not None else {}

    loaded_comments = []
    loaded_uuids: set[str] = set()

    for order, meta in enumerate(comments, 1):
        comment = Comment(
            user=sys_user,
            content_type=ct,
            object_id=obj.pk,
            type=Comment.STRUCTURE,
            body=meta.description if meta.description else "",
        )
        # The `id` cell is not the identity of a comment: its position under the parent is (spec 6.9).
        meta.id = None
        comment, metadata = _create_or_update_metadata(
            dataset, meta, comment, order, metadata_version=metadata_version, metadata_cache=local_cache
        )
        uuid_ = comment_uuid(parent_uuid, order)
        metadata.uuid = uuid_
        metadata.save(update_fields=["uuid"])
        element = _load_comment_element(metadata_version, meta, uuid_, parent_uuid, parent_model, index)
        loaded_uuids.add(element.uuid)
        comment.element_type = ContentType.objects.get_for_model(VersionElement)
        comment.element_id = element.pk
        comment.save(update_fields=["element_type", "element_id"])
        loaded_comments.append(comment)
        _create_errors(meta.errors, comment)

    # Bulk delete — remove comments that are not present in the incoming manifest.
    loaded_comment_ids = {c.pk for c in loaded_comments if c.pk}
    removed_comment_ids = existing_comment_ids - loaded_comment_ids
    if removed_comment_ids:
        # The legacy `Metadata` row of a comment went with the comment through `Comment.metadata`, which is gone.
        Metadata.objects.filter(
            content_type=ContentType.objects.get_for_model(Comment), object_id__in=removed_comment_ids
        ).delete()
        Comment.objects.filter(pk__in=removed_comment_ids).delete()
    _remove_comment_rows(metadata_version, parent_uuid, loaded_uuids)


def _load_comment_element(
    version: Version,
    meta: struct.Comment,
    uuid_: str,
    parent_uuid: str,
    parent_model: type[models.Model] | None,
    index: _ProvisionalIndex | None,
) -> VersionElement:
    """Writes the comment row of `version` from the manifest row `meta` (spec 6.2, task 35-0-1).

    The text goes in the language the import runs in, as `_load_model_element`. `index` is None for a dataset or
    manifest comment, which is not a row of the document. Returns the `VersionElement` row of the comment.
    """
    language = get_language() or settings.LANGUAGE_CODE
    status = _get_status(meta.status)
    values = {
        "uri": meta.uri or "",
        "parent_uuid": parent_uuid,
        "parent_element_type_id": ContentType.objects.get_for_model(parent_model).pk if parent_model else None,
        "ref": meta.ref or "",
        "source": meta.source or "",
        "prepare": meta.prepare or "",
        "level_given": meta.level_given,
        "status": status.codename if status else "",
        "access": _get_access(_parse_access(meta.access)),
        "title": {language: meta.title or ""},
        "description": {language: meta.description or ""},
    }
    position = index.take() if index is not None else None
    existing = VersionElement.objects.filter(version=version, uuid=uuid_).first()
    if existing is None:
        return add_element(version, StructureComment, values, index=position, element_uuid=uuid_)
    if existing.current_id is None:
        # A comment the draft removed comes back as its parent variation, as the restore rule gives (spec 6.3).
        VersionElement.objects.filter(pk=existing.pk).update(current_id=existing.previous_id)
    row = edit_element(version, uuid_, values, index=position)
    if row.index != position:
        reorder(version, uuid_, position)
    return row


def _remove_comment_rows(version: Version, parent_uuid: str, keep: set[str]) -> None:
    """Removes the comment rows of the parent `parent_uuid` in `version`, but those in `keep` (spec 6.2, 35-0-1)."""
    for row in _current_rows(version, StructureComment, StructureComment.objects.filter(parent_uuid=parent_uuid)):
        if row.uuid not in keep:
            delete_element(version, row.uuid)


def _clean_errors(obj: models.Model):
    ct = ContentType.objects.get_for_model(obj)
    Comment.objects.filter(content_type=ct, object_id=obj.pk, type=Comment.STRUCTURE_ERROR).delete()


def _create_errors(errors: List[str], obj: models.Model):
    ct = ContentType.objects.get_for_model(obj)
    sys_user = _get_sys_user()

    if not errors:
        return

    for error in errors:
        Comment.objects.create(
            user=sys_user,
            content_type=ct,
            object_id=obj.pk,
            type=Comment.STRUCTURE_ERROR,
            body=error,
        )

        Task.objects.create(
            title=f"Rasta klaida duomenyse: {ct}, id: {obj.pk}",
            description=f"Duomenyse {ct}, id: {obj.pk} aptikta klaida.",
            content_type=ct,
            object_id=obj.pk,
            status=Task.CREATED,
            user=sys_user,
        )


def _parse_prepare(prepare: str, meta: struct.Metadata) -> dict:
    if prepare:
        try:
            return spinta_adapter.parse_expression(prepare)
        except BaseException as e:
            if hasattr(meta, "errors"):
                meta.errors.append(_(f'Klaida skaitant formulę "{prepare}"": {e}'))
    return {}


def _default_language() -> bool:
    """True when the import runs in the default language. `Metadata` texts follow it only, until task 35-1 (spec 6.9)."""
    return (get_language() or settings.LANGUAGE_CODE) == settings.LANGUAGE_CODE


# The element table of each legacy object the import writes (spec 6.2). A row of another kind is not the object's row.
_ELEMENT_OF_LEGACY: dict[type[models.Model], type[models.Model]] = {
    Dataset: DatasetHeader,
    Model: ModelElement,
    Property: PropertyElement,
    EnumItem: EnumItemElement,
    ParamItem: ParamItemElement,
    Prefix: PrefixElement,
    ModelScope: ModelScopeElement,
    Base: BaseElement,
    DatasetDistribution: DistributionElement,
    Comment: StructureComment,
}


def _existing_row(
    version: Version, uuid_: str, obj: models.Model, metadata_cache: MetadataCache | None
) -> VersionElement | None:
    """The element row of `uuid_` in `version`, from the cache when it has the uuid. None for another element kind."""
    key = _metadata_uuid_key(uuid_)
    row = metadata_cache.get(key) if metadata_cache else None
    if row is None:
        row = VersionElement.objects.filter(version=version, uuid=key).first()
    element = _ELEMENT_OF_LEGACY.get(type(obj))
    if row is None or (element is not None and row.element_type_id != ContentType.objects.get_for_model(element).pk):
        return None
    return row


def _mirror_metadata(dataset: Dataset, version: Version, uuid_: str, obj: models.Model) -> Metadata | None:
    """The `Metadata` row that mirrors the legacy object `obj` of the element `uuid_` (spec 6.9, D-017).

    Its `object_id` is the link to the legacy row, which no element row holds. Only the update branch reads it.
    """
    return Metadata.objects.filter(
        uuid=uuid_, content_type=ContentType.objects.get_for_model(obj), dataset=dataset, metadata_version=version
    ).first()


def _changed_from(row: VersionElement, obj_meta: struct.Metadata, obj: models.Model, version: Version) -> bool:
    """True when the manifest row changes a value the element row holds (the `draft` flag of the mirror, spec 6.3).

    A deleted row counts as a change. The values are those the forms show, as `_get_access` and the codename give them.
    """
    if row.current_id is None:
        return True
    child = row.current
    status = _get_status(obj_meta.status)
    status_code = status.codename if status else ""
    access = _get_access(_parse_access(obj_meta.access))
    if isinstance(obj, Dataset):
        return child.name != obj_meta.name
    if isinstance(obj, Model):
        base = base_element(version, row.uuid)
        base_name = obj_meta.base.name if getattr(obj_meta, "base", None) else ""
        return (
            child.name != obj_meta.name
            or child.ref != (obj_meta.ref or "")
            or child.level_given != obj_meta.level_given
            or child.status != status_code
            or (base.name if base else "") != base_name
        )
    if isinstance(obj, Property):
        type_args = ", ".join(obj_meta.type_args) if getattr(obj_meta, "type_args", None) else ""
        return (
            child.name != obj_meta.name
            or child.type != (getattr(obj_meta, "type", "") or "")
            or child.status != status_code
            or child.required != bool(obj_meta.required)
            or child.unique != bool(obj_meta.unique)
            or child.type_args != type_args
            or child.ref != (obj_meta.ref or "")
            or child.level_given != obj_meta.level_given
            or child.access != access
        )
    if isinstance(obj, EnumItem):
        return child.prepare != (obj_meta.prepare or "") or child.source != (obj_meta.source or "")
    return False


def _create_or_update_metadata(
    dataset: Dataset,
    obj_meta: struct.Metadata,
    obj: models.Model,
    order: int = None,
    metadata_version: Version = None,
    metadata_cache: MetadataCache | None = None,
) -> Tuple[models.Model, struct.Metadata]:
    if metadata_version is not None:
        _ensure_draft(metadata_version)
    row = _existing_row(metadata_version, obj_meta.id, obj, metadata_cache) if obj_meta.id else None
    metadata = _mirror_metadata(dataset, metadata_version, row.uuid, obj) if row is not None else None
    if metadata:
        type_args = ", ".join(obj_meta.type_args) if hasattr(obj_meta, "type_args") and obj_meta.type_args else None
        access = _parse_access(obj_meta.access)
        visibility = _parse_visibility(obj_meta.visibility)
        status = _get_status(obj_meta.status)
        metadata.draft = _changed_from(row, obj_meta, obj, metadata_version)

        metadata.uuid = _metadata_uuid_key(obj_meta.id) if obj_meta.id else metadata.uuid
        metadata.name = obj_meta.name if hasattr(obj_meta, "name") else ""
        metadata.type = obj_meta.type if hasattr(obj_meta, "type") else ""
        metadata.ref = obj_meta.ref
        metadata.source = obj_meta.source
        metadata.prepare = obj_meta.prepare
        metadata.prepare_ast = _parse_prepare(obj_meta.prepare, obj_meta)
        metadata.level = obj_meta.level
        metadata.level_given = obj_meta.level_given
        metadata.access = access
        metadata.visibility = visibility
        metadata.eli = obj_meta.eli
        metadata.status = status
        metadata.uri = obj_meta.uri
        metadata.version = metadata.version + 1 if metadata.version else 1
        if _default_language():
            metadata.title = obj_meta.title
            metadata.description = obj_meta.description
        metadata.count = obj_meta.count
        metadata.order = order
        metadata.required = obj_meta.required if hasattr(obj_meta, "required") else None
        metadata.unique = obj_meta.unique if hasattr(obj_meta, "unique") else None
        metadata.type_args = type_args
        metadata.metadata_version = metadata_version
        metadata.save()

        # Don't resolve GenericForeignKey target (would cause extra reads).
        obj.pk = metadata.object_id
    else:
        ct = ContentType.objects.get_for_model(obj)
        if not obj.pk:
            obj.save()
        if not obj_meta.id:
            obj_meta.id = uuid.uuid4()

        metadata = Metadata.objects.create(
            dataset=dataset,
            uuid=_metadata_uuid_key(obj_meta.id),
            name=obj_meta.name if hasattr(obj_meta, "name") else "",
            type=obj_meta.type if hasattr(obj_meta, "type") else "",
            ref=obj_meta.ref,
            source=obj_meta.source,
            prepare=obj_meta.prepare,
            prepare_ast=_parse_prepare(obj_meta.prepare, obj_meta),
            level=obj_meta.level,
            level_given=obj_meta.level_given,
            access=_parse_access(obj_meta.access),
            visibility=_parse_visibility(obj_meta.visibility),
            eli=obj_meta.eli,
            count=obj_meta.count,
            status=_get_status(obj_meta.status),
            uri=obj_meta.uri,
            version=1,
            title=obj_meta.title if _default_language() else "",
            description=obj_meta.description if _default_language() else "",
            order=order,
            content_type=ct,
            object_id=obj.pk,
            required=obj_meta.required if hasattr(obj_meta, "required") else None,
            unique=obj_meta.unique if hasattr(obj_meta, "unique") else None,
            type_args=", ".join(obj_meta.type_args) if hasattr(obj_meta, "type_args") and obj_meta.type_args else None,
            metadata_version=metadata_version,
        )

    return obj, metadata


def _link_distributions(
    dataset_meta: struct.Dataset,
    dataset: Dataset,
    metadata_version: Version,
    metadata_cache: MetadataCache = None,
    *,
    index: _ProvisionalIndex,
    legacy_models: dict[str, int],
):
    """Link distribution metadata to dataset distributions."""
    if dataset_meta.resources:
        _link_resource_distributions(
            dataset_meta,
            dataset,
            metadata_version,
            metadata_cache=metadata_cache,
            index=index,
            legacy_models=legacy_models,
        )


def _link_resource_distributions(
    dataset_meta: struct.Dataset,
    dataset: Dataset,
    metadata_version: Version,
    metadata_cache: MetadataCache = None,
    *,
    index: _ProvisionalIndex,
    legacy_models: dict[str, int],
):
    """Link each resource as a separate distribution (spec 6.2, D-028).

    A resource's uuid is its manifest id, else the uuid of the resource row of the version with its name. Its legacy
    distribution is the one of the dataset in the version whose `element_uuid` is that uuid, so no `Metadata` is read.
    """
    resources = list(dataset_meta.resources.values())
    if not resources:
        return

    uuid_by_name = _current_uuids(
        metadata_version, DistributionElement, DistributionElement.objects.all(), lambda element: element.name
    )
    for resource_meta in resources:
        if not resource_meta.id and (uuid_ := uuid_by_name.get(resource_meta.name)):
            resource_meta.id = uuid_

    distribution_by_uuid: dict[str, DatasetDistribution] = {}
    keys = [_metadata_uuid_key(resource_meta.id) for resource_meta in resources if resource_meta.id]
    if keys:
        for distribution in DatasetDistribution.objects.filter(
            dataset=dataset, metadata_version=metadata_version, element_uuid__in=keys
        ).order_by("pk"):
            distribution_by_uuid.setdefault(distribution.element_uuid, distribution)

    loaded_element_uuids: set[str] = set()
    # The distributions of the version before this import, and the ones that hold a model now (D-029).
    pre_existing = set(
        DatasetDistribution.objects.filter(dataset=dataset, metadata_version=metadata_version).values_list(
            "element_uuid", flat=True
        )
    )
    released_candidates = _model_holders(metadata_version) & pre_existing

    distribution_comments_by_object_id: dict[int, list[Comment]] = {}
    existing_distribution_ids = {distribution.pk for distribution in distribution_by_uuid.values()}
    if existing_distribution_ids:
        distribution_comment_ct = ContentType.objects.get_for_model(DatasetDistribution)
        existing_distribution_comments = Comment.objects.filter(
            content_type=distribution_comment_ct,
            object_id__in=list(existing_distribution_ids),
            type=Comment.STRUCTURE,
        ).only("pk", "object_id")
        for comment in existing_distribution_comments:
            distribution_comments_by_object_id.setdefault(comment.object_id, []).append(comment)

    for i, resource_meta in enumerate(resources):
        title = resource_meta.title or dataset_meta.title or resource_meta.name

        distribution = distribution_by_uuid.get(_metadata_uuid_key(resource_meta.id)) if resource_meta.id else None
        if distribution is None:
            distribution = _create_distribution_with_status_update(
                dataset=dataset,
                download_url=resource_meta.source,
                title=resource_meta.name,
                description=resource_meta.description,
                metadata_version=metadata_version,
            )
        else:
            distribution.download_url = resource_meta.source

        distribution.set_current_language("lt")
        distribution.title = title

        distribution, metadata = _create_or_update_metadata(
            dataset,
            resource_meta,
            distribution,
            i,
            metadata_version=metadata_version,
            metadata_cache=metadata_cache,
        )
        distribution.element_uuid = metadata.uuid
        loaded_element_uuids.add(
            _load_distribution_element(
                metadata_version,
                resource_meta,
                metadata.uuid,
                distribution,
                dataset_meta,
                index.take(),
            )
        )

        _load_params(
            dataset,
            resource_meta.params,
            distribution,
            metadata_version,
            metadata_cache=metadata_cache,
            owner_uuid=metadata.uuid,
            index=index,
        )
        _clean_errors(distribution)
        _load_comments(
            dataset,
            resource_meta.comments,
            distribution,
            metadata_version,
            existing_comments=distribution_comments_by_object_id.get(distribution.pk, []),
            metadata_cache=metadata_cache,
            parent_uuid=metadata.uuid,
            parent_model=DistributionElement,
            index=index,
        )
        _link_models_to_distribution(
            dataset,
            resource_meta,
            distribution,
            metadata.uuid,
            metadata_version,
            legacy_models=legacy_models,
        )

        distribution.save()

        if resource_meta.errors:
            _create_errors(resource_meta.errors, dataset.current_structure)

    _release_distributions(dataset, metadata_version, released_candidates - _model_holders(metadata_version))
    _remove_stale_distribution_rows(dataset, metadata_version, loaded_element_uuids)


def _model_holders(version: Version) -> set[str]:
    """The uuids of the resources that hold a model of `version` (the model rows' `distribution_uuid`, spec 6.2)."""
    rows = _current_rows(version, ModelElement, ModelElement.objects.all())
    children = ModelElement.objects.in_bulk([row.current_id for row in rows])
    return {
        children[row.current_id].distribution_uuid
        for row in rows
        if row.current_id in children and children[row.current_id].distribution_uuid
    }


def _release_distributions(dataset: Dataset, version: Version, element_uuids: set[str]) -> None:
    """Takes the distributions `element_uuids` of the dataset out of `version`: no model holds them now (D-029).

    The same writes as `delete_resource_metadata_if_has_no_models`, without reading the legacy `Model` rows.
    """
    if not element_uuids:
        return
    for distribution in DatasetDistribution.objects.filter(
        dataset=dataset, metadata_version=version, element_uuid__in=element_uuids
    ):
        distribution.metadata_version = None
        distribution.save(update_fields=["metadata_version"])
        distribution.metadata.all().delete()


def _load_distribution_element(
    version: Version,
    meta: struct.Resource,
    uuid_: str,
    distribution: DatasetDistribution,
    dataset_meta: struct.Dataset,
    index: int,
) -> str:
    """Writes the resource row of `version` from the manifest row `meta` (spec 6.2, 6.9).

    `uuid_` is the uuid of the resource, the same in every version (the manifest id, else the row of its name, D-028).
    `title` and `description` are the distribution's rendered texts, not the manifest cells: the export writes the
    distribution's translation, which the import fills with `meta.title` or the dataset's (spec 6.9). The text goes in the
    language the import runs in, as `_load_model_element`. Returns `uuid_`.
    """
    language = get_language() or settings.LANGUAGE_CODE
    title = meta.title or dataset_meta.title or meta.name or ""
    description = distribution.safe_translation_getter("description", any_language=True) or ""
    values = {
        "name": meta.name or "",
        "uri": meta.uri or "",
        "type": meta.type or "",
        "ref": meta.ref or "",
        "source": meta.source or "",
        "prepare": meta.prepare or "",
        "level_given": meta.level_given,
        "access": _get_access(_parse_access(meta.access)),
        "title": {language: title},
        "description": {language: description},
    }
    if not VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        add_element(version, DistributionElement, values, index=index, element_uuid=uuid_)
    else:
        row = edit_element(version, uuid_, values, index=index)
        if row.index != index:
            reorder(version, uuid_, index)
    return uuid_


def _remove_stale_distribution_rows(dataset: Dataset, version: Version, loaded: set[str]) -> None:
    """Removes the resource rows of `version` whose distribution has left it (spec 6.2, D-028).

    A distribution the import no longer lists keeps its row, as its legacy row stays in the version. A distribution that
    leaves the version (its last model is dropped, `delete_resource_metadata_if_has_no_models`) takes its row with it.
    """
    kept = (
        set(
            DatasetDistribution.objects.filter(dataset=dataset, metadata_version=version).values_list(
                "element_uuid", flat=True
            )
        )
        | loaded
    )
    for row in _current_rows(version, DistributionElement, DistributionElement.objects.all()):
        if row.uuid not in kept:
            _remove_comment_rows(version, row.uuid, set())
            delete_element(version, row.uuid)


def _create_distribution_with_status_update(
    dataset: Dataset,
    download_url: str,
    title: str | None = None,
    description: str | None = None,
    format=None,
    metadata_version: Version = None,
) -> DatasetDistribution:
    """Create a distribution and update dataset status if needed."""

    distribution_ct = ContentType.objects.get_for_model(DistributionElement)
    has_distribution = VersionElement.objects.filter(
        version__dataset=dataset, element_type=distribution_ct, current_id__isnull=False
    ).exists()
    if not has_distribution and dataset.is_public:
        dataset.status = Dataset.HAS_DATA
        dataset.save()

        sys_user, _ = User.objects.get_or_create(email=settings.SYSTEM_USER_EMAIL)
        Comment.objects.create(
            content_type=ContentType.objects.get_for_model(dataset),
            object_id=dataset.pk,
            user=sys_user,
            type=Comment.STATUS,
            status=Comment.OPENED,
        )

    distribution_data = {
        "dataset": dataset,
        "download_url": download_url,
        "type": "URL",
        "metadata_version": metadata_version,
    }

    if title:
        distribution_data["title"] = title
    if description:
        distribution_data["description"] = description
    if format:
        distribution_data["format"] = format

    return DatasetDistribution.objects.create(**distribution_data)


def _link_models_to_distribution(
    dataset: Dataset,
    meta_with_models: struct.Dataset,
    distribution: DatasetDistribution,
    distribution_uuid: str,
    metadata_version: Version = None,
    *,
    legacy_models: dict[str, int],
):
    """Link the models of the resource to the given distribution (spec 6.2, D-029).

    The legacy pk of each model is the one `_load_models` wrote (`legacy_models`). The FK is written by pk, with no read.
    A UAPI distribution takes no model (the rule of `Model.save`).
    """
    pk_by_uuid = {}
    for model_meta in meta_with_models.models.values():
        if model_meta.id and (pk := legacy_models.get(_metadata_uuid_key(model_meta.id))):
            pk_by_uuid[_metadata_uuid_key(model_meta.id)] = pk
    if pk_by_uuid and distribution.format and distribution.format.extension == "UAPI":
        raise ValidationError(_("Negalima priskirti Saugyklos API pateikties. Pasirinkite kitą pateiktį."))

    for uuid_, pk in pk_by_uuid.items():
        Model.objects.filter(pk=pk).update(distribution=distribution)
        # A model with no row in the version (its errors) has none to write.
        if VersionElement.objects.filter(version=metadata_version, uuid=uuid_).exists():
            edit_element(metadata_version, uuid_, {"distribution_uuid": distribution_uuid})


def _link_models(
    dataset: Dataset,
    dataset_meta: struct.Dataset,
    metadata_version: Version,
    metadata_cache: MetadataCache | None = None,
    *,
    legacy_models: dict[str, int],
    legacy_props: dict[str, int],
    index: _ProvisionalIndex,
) -> None:
    """Links the models of `dataset_meta` to their bases and reference properties (spec 5.8, 6.4).

    `legacy_models` and `legacy_props` are the legacy pks `_load_models` wrote, by element uuid (D-022). The links are
    written by pk, with no read of the legacy rows (D-026).
    """
    model_ct = ContentType.objects.get_for_model(Model)

    for model_meta in dataset_meta.models.values():
        if not model_meta.id:
            continue
        model_uuid = _metadata_uuid_key(model_meta.id)
        if model_pk := legacy_models.get(model_uuid):
            base_linked = _link_base(
                dataset,
                model_meta.base,
                model_pk,
                metadata_version,
                metadata_cache=metadata_cache,
                model_uuid=model_uuid,
                legacy_models=legacy_models,
                index=index,
            )

            if model_meta.ref and model_meta.ref_props:
                ref_prop_names = [name for name in model_meta.ref_props if name]
                props_by_name: dict[str, int] = {}
                if ref_prop_names:
                    rows = _current_rows(
                        metadata_version,
                        PropertyElement,
                        PropertyElement.objects.filter(model_uuid=model_uuid, name__in=ref_prop_names),
                    )
                    props_by_name = {row.name: legacy_props[row.uuid] for row in rows if row.uuid in legacy_props}

                PropertyList.objects.filter(
                    content_type=model_ct, object_id=model_pk, metadata_version=metadata_version
                ).delete()
                for order, prop_name in enumerate(model_meta.ref_props, 1):
                    if ref_prop_pk := props_by_name.get(prop_name):
                        PropertyList.objects.create(
                            content_type=model_ct,
                            object_id=model_pk,
                            order=order,
                            property_id=ref_prop_pk,
                            metadata_version=metadata_version,
                        )

            _link_properties(
                dataset,
                model_pk,
                model_meta,
                metadata_version,
                model_uuid=model_uuid,
                legacy_models=legacy_models,
                legacy_props=legacy_props,
            )
            # The average level of the model, from the levels the import wrote (spec 6.2, D-026).
            levels = [model_meta.level]
            levels += [
                prop.level
                for prop in model_meta.properties.values()
                if prop.id and _metadata_uuid_key(prop.id) in legacy_props
            ]
            if base_linked:
                levels.append(model_meta.base.level)
            levels = [level for level in levels if level is not None]
            if levels:
                Metadata.objects.filter(
                    content_type=model_ct, object_id=model_pk, metadata_version=metadata_version
                ).update(average_level=round(sum(levels) / len(levels)))

    # The legacy bases of this version that no model uses any more (D-026): one delete, with no read.
    Base.objects.filter(metadata_version=metadata_version, base_models__isnull=True).delete()


def resolve_base_model(name: str, metadata_version: Version) -> VersionElement | None:
    """The model row named `name`, from `metadata_version` or from a released version of its resource (D-022).

    1.  Model and Base in the same file: the model row of `metadata_version` is used.
    2.  Otherwise the model must be in the latest released version of the resource that owns it. Drafts are
        ignored, and a model that the latest release no longer has does not resolve (spec 5.8, 6.4).
    """
    rows = VersionElement.objects.filter(
        element_type=ContentType.objects.get_for_model(ModelElement), name=name, current_id__isnull=False
    ).select_related("version__dataset")
    if same_version := rows.filter(version=metadata_version).order_by("-pk").first():
        return same_version

    released = rows.filter(version__draft=False).order_by(
        "-version__major", "-version__minor", "-version__patch", "-version__id"
    )
    for row in released:
        if latest_released_version(row.version.dataset) == row.version:
            return row
    return None


def _legacy_pk(
    row: VersionElement, metadata_version: Version, handles: dict[str, int], obj: type[models.Model]
) -> int | None:
    """The legacy pk of the element row `row` (D-022). None when there is none.

    A row of `metadata_version` is the import's own handle (`handles`, by element uuid). A row of another version has only
    its `Metadata` mirror (D-017), so that read stays until the owner picks a legacy key.
    """
    if row.version_id == metadata_version.pk:
        return handles.get(row.uuid)
    mirror = _mirror_metadata(row.version.dataset, row.version, row.uuid, obj)
    return mirror.object_id if mirror else None


def _link_base(
    dataset: Dataset,
    meta: struct.Base,
    model_pk: int,
    metadata_version: Version,
    metadata_cache: MetadataCache = None,
    *,
    model_uuid: str,
    legacy_models: dict[str, int],
    index: _ProvisionalIndex,
) -> bool:
    """Links the base of the model `model_pk` by pk (D-026). Returns True when the model is linked to a base now."""
    if meta:
        if meta.errors:
            _create_errors(meta.errors, Model(pk=model_pk))
        else:
            if base_row := resolve_base_model(meta.name, metadata_version):
                # A model that shares a base name takes the uuid of the row of that name (spec 6.2).
                if not meta.id and (
                    holders := _current_rows(metadata_version, BaseElement, BaseElement.objects.filter(name=meta.name))
                ):
                    meta.id = holders[0].uuid

                base = Base(
                    model_id=_legacy_pk(base_row, metadata_version, legacy_models, Model),
                    metadata_version=metadata_version,
                )
                base, metadata = _create_or_update_metadata(
                    dataset, meta, base, metadata_version=metadata_version, metadata_cache=metadata_cache
                )
                element_uuid = _load_base_element(metadata_version, meta, metadata.uuid, model_uuid, index)
                _load_comments(
                    dataset,
                    meta.comments,
                    base,
                    metadata_version,
                    metadata_cache=metadata_cache,
                    parent_uuid=element_uuid,
                    parent_model=BaseElement,
                    index=index,
                )
                _remove_base_rows(metadata_version, model_uuid, keep=element_uuid)

                Model.objects.filter(pk=model_pk).update(base_id=base.pk)
                _create_errors(meta.errors, base)
                return True
            else:
                meta.errors.append(
                    _(
                        f"Nepavyko susieti bazinio modelio „{meta.name}“. "
                        f"Įsitikinkite, kad jis egzistuoja ir turi patvirtintą (stabilią) versiją."
                    )
                )
                _create_errors(meta.errors, Model(pk=model_pk))
    else:
        _remove_base_rows(metadata_version, model_uuid)
        Model.objects.filter(pk=model_pk).update(base=None)
    return False


def _load_base_element(
    version: Version, meta: struct.Base, base_uuid: str, model_uuid: str, index: _ProvisionalIndex
) -> str:
    """Writes the base row of the model `model_uuid` in `version`, with its content (spec 6.2, 6.9).

    The text goes in the language the import runs in, as `_load_model_element`. Returns the uuid of the row, which
    `_base_uuid_for` chooses.
    """
    language = get_language() or settings.LANGUAGE_CODE
    uuid_ = _base_uuid_for(version, model_uuid, base_uuid)
    values = {
        "name": meta.name or "",
        "uri": meta.uri or "",
        "model_uuid": model_uuid,
        "ref": meta.ref or "",
        "source": meta.source or "",
        "prepare": meta.prepare or "",
        "level_given": meta.level_given,
        "access": _get_access(_parse_access(meta.access)),
        "title": {language: meta.title or ""},
        "description": {language: meta.description or ""},
    }
    if not VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        add_element(version, BaseElement, values, index=index.take(), element_uuid=uuid_)
    else:
        row = edit_element(version, uuid_, values, index=index.take())
        if row.index != index.last:
            reorder(version, uuid_, index.last)
    return uuid_


def _base_uuid_for(version: Version, model_uuid: str, base_uuid: str) -> str:
    """`base_uuid`, the uuid of the legacy Base row, unless another model of `version` holds it (spec 6.2).

    Two models with the same base name share one legacy Base row, so the later one gets a uuid of its own.
    """
    holder = VersionElement.objects.filter(version=version, uuid=base_uuid).first()
    if holder is None or _base_owner(holder) == model_uuid:
        return base_uuid
    return base_element_uuid(model_uuid, base_uuid)


def _base_owner(row: VersionElement) -> str | None:
    """The model uuid of a base row, from its current or previous variation. None for another element type."""
    element = row.current or row.previous
    return element.model_uuid if isinstance(element, BaseElement) else None


def _remove_base_rows(version: Version, model_uuid: str, keep: str | None = None) -> None:
    """Removes the base rows of the model `model_uuid` in `version`, but the row `keep` (spec 6.2).

    With no `keep`, the model has no base in the version, or is removed with its base.
    """
    for row in _current_rows(version, BaseElement, BaseElement.objects.filter(model_uuid=model_uuid)):
        if row.uuid != keep:
            _remove_comment_rows(version, row.uuid, set())
            delete_element(version, row.uuid)


def model_element_values(
    metadata: Metadata, *, ref: str, is_parameterized: bool, distribution_uuid: str
) -> dict[str, Any]:
    """The element values of a model that a model form writes, as its legacy `Metadata` row has them (spec 6.9, D-041).

    `ref` is the key list (the names, in order). `type` and `access` are not in the model forms, so they are not
    written, and the element keeps them.
    """
    language = get_language() or settings.LANGUAGE_CODE
    return {
        "name": metadata.name or "",
        "uri": metadata.uri or "",
        "ref": ref,
        "source": metadata.source or "",
        "prepare": metadata.prepare or "",
        "level_given": _int_or_none(metadata.level_given),
        "status": metadata.status.codename if metadata.status else "",
        "visibility": _get_visibility(_int_or_none(metadata.visibility)),
        "eli": metadata.eli or "",
        "title": {language: metadata.title or ""},
        "description": {language: metadata.description or ""},
        "distribution_uuid": distribution_uuid,
        "is_parameterized": is_parameterized,
    }


def property_element_values(metadata: Metadata, *, model_uuid: str, ref_props: str) -> dict[str, Any]:
    """The element values of a property that a property form writes, as its legacy `Metadata` row has them (spec 6.9).

    `ref` is the legacy `Metadata.ref` (the reference model's name, or the other reference text). `ref_props` is the
    keys of the reference, in order, as `PropertyList` holds them (D-041).
    """
    language = get_language() or settings.LANGUAGE_CODE
    return {
        "name": metadata.name or "",
        "uri": metadata.uri or "",
        "model_uuid": model_uuid,
        "type": metadata.type or "",
        "type_args": metadata.type_args or "",
        "required": bool(metadata.required),
        "unique": bool(metadata.unique),
        "ref": metadata.ref or "",
        "ref_props": ref_props,
        "source": metadata.source or "",
        "prepare": metadata.prepare or "",
        "level_given": _int_or_none(metadata.level_given),
        "status": metadata.status.codename if metadata.status else "",
        "access": _get_access(_int_or_none(metadata.access)),
        "visibility": _get_visibility(_int_or_none(metadata.visibility)),
        "eli": metadata.eli or "",
        "title": {language: metadata.title or ""},
        "description": {language: metadata.description or ""},
    }


def base_element_values(*, name: str, ref: str, level_given: Any) -> dict[str, Any]:
    """The element values of a base that a model form writes (spec 6.9, D-041). The text and access are not in the form."""
    return {"name": name, "ref": ref, "level_given": _int_or_none(level_given)}


def write_model_base(
    version: Version, model_uuid: str, base_uuid: str | None, values: Mapping[str, Any] | None
) -> None:
    """Sets the base row of the model `model_uuid` in the draft `version` (spec 6.2, D-041).

    `values` None removes the model's base rows. Otherwise the row of `base_uuid` is edited or added, and the model's other
    base rows are removed. `base_uuid` None keeps the uuid of the model's current base row (a new uuid when it has none).
    """
    _ensure_draft(version)
    if values is None:
        _remove_base_rows(version, model_uuid)
        return
    if base_uuid is None:
        current = _current_rows(version, BaseElement, BaseElement.objects.filter(model_uuid=model_uuid))
        base_uuid = current[0].uuid if current else str(uuid.uuid4())
    element_uuid = _base_uuid_for(version, model_uuid, base_uuid)
    _remove_base_rows(version, model_uuid, keep=element_uuid)
    values = {**values, "model_uuid": model_uuid}
    if VersionElement.objects.filter(version=version, uuid=element_uuid).exists():
        edit_element(version, element_uuid, values, index=0)  # a deleted row is restored at the first position
    else:
        add_element(version, BaseElement, values, element_uuid=element_uuid)


def rename_references(version: Version, old_name: str, new_name: str) -> None:
    """Renames the base rows and the reference properties of `version` that name the model `old_name` (spec 6.2).

    Found by name in the draft's element rows, so a copy with no legacy rows is renamed too.
    """
    for row in _current_rows(version, BaseElement, BaseElement.objects.filter(name=old_name)):
        edit_element(version, row.uuid, {"name": new_name})
    for row in _current_rows(version, PropertyElement, PropertyElement.objects.filter(ref=old_name)):
        edit_element(version, row.uuid, {"ref": new_name})


def _write_ref_props(version: Version, uuid_: str, names: list[str]) -> None:
    """Writes the keys a reference resolved to, as the `PropertyList` rows have them (spec 6.2)."""
    if VersionElement.objects.filter(version=version, uuid=uuid_).exists():
        edit_element(version, uuid_, {"ref_props": ", ".join(names)})


def _link_properties(
    dataset: Dataset,
    model_pk: int,
    model_meta: struct.Model,
    metadata_version: Version,
    *,
    model_uuid: str,
    legacy_models: dict[str, int],
    legacy_props: dict[str, int],
):
    """Links the properties of the model `model_pk` to their derived parents, reference models and reference keys.

    The rows are the element rows of `metadata_version`. `legacy_models` and `legacy_props` are the import's handles
    (D-022), and the links are written by pk (D-026). Spec 6.2, 6.4.
    """
    ct = ContentType.objects.get_for_model(Property)
    prop_rows = _current_rows(metadata_version, PropertyElement, PropertyElement.objects.filter(model_uuid=model_uuid))
    prop_pks = {row.uuid: legacy_props[row.uuid] for row in prop_rows if row.uuid in legacy_props}

    # Cache lookups per ref-model, but only for the ref-prop names we actually need.
    ref_model_props_by_name: dict[int, dict[str, int]] = {}
    # The implicit parents of this run, by name (D-024).
    implicit: dict[str, int] = {}

    for prop_meta in model_meta.properties.values():
        if not prop_meta.id:
            continue
        if prop_pk := prop_pks.get(_metadata_uuid_key(prop_meta.id)):
            if "." in prop_meta.name:
                _link_denorm_props(
                    dataset,
                    prop_meta,
                    model_pk,
                    prop_pk,
                    metadata_version,
                    model_uuid=model_uuid,
                    legacy_props=legacy_props,
                    implicit=implicit,
                )

            if prop_meta.type in ("ref", "backref", "generic") and prop_meta.ref:
                # Stripping `property.ref` is needed during linking to find the related model, if it exists.
                property_meta_ref = prop_meta.ref.lstrip("/")
                # The target is found by its element row: this version, else the latest release of its dataset (5.8, 6.4).
                ref_row = resolve_base_model(property_meta_ref, metadata_version)
                if ref_row and (ref_model_pk := _legacy_pk(ref_row, metadata_version, legacy_models, Model)):
                    Property.objects.filter(pk=prop_pk).update(ref_model_id=ref_model_pk)

                    ref_props_needed = [n for n in prop_meta.ref_props if n]
                    if ref_props_needed:
                        ref_props_map = ref_model_props_by_name.setdefault(ref_model_pk, {})
                        missing_names = [n for n in set(ref_props_needed) if n not in ref_props_map]
                        if missing_names:
                            ref_rows = _current_rows(
                                ref_row.version,
                                PropertyElement,
                                PropertyElement.objects.filter(model_uuid=ref_row.uuid, name__in=missing_names),
                            )
                            ref_props_map.update(
                                {
                                    row.name: pk
                                    for row in ref_rows
                                    if (pk := _legacy_pk(row, metadata_version, legacy_props, Property))
                                }
                            )

                        PropertyList.objects.filter(
                            content_type=ct, object_id=prop_pk, metadata_version=metadata_version
                        ).delete()
                        resolved_names = []
                        for order, ref_prop_name in enumerate(prop_meta.ref_props, 1):
                            if ref_prop_pk := ref_props_map.get(ref_prop_name):
                                resolved_names.append(ref_prop_name)
                                PropertyList.objects.create(
                                    content_type=ct,
                                    object_id=prop_pk,
                                    property_id=ref_prop_pk,
                                    order=order,
                                    metadata_version=metadata_version,
                                )
                        _write_ref_props(metadata_version, _metadata_uuid_key(prop_meta.id), resolved_names)
                    else:
                        # If there are no ref-props, still clear stale PropertyList rows.
                        PropertyList.objects.filter(
                            content_type=ct, object_id=prop_pk, metadata_version=metadata_version
                        ).delete()
                        _write_ref_props(metadata_version, _metadata_uuid_key(prop_meta.id), [])
                else:
                    message = _(
                        "Nepavyko susieti savybės „%(name)s“ per nurodytą ryšį „%(ref)s“. "
                        "Įsitikinkite, kad nurodytas modelis egzistuoja."
                    ) % {"name": prop_meta.name, "ref": prop_meta.ref}
                    _create_errors([message], Model(pk=model_pk))

    # The implicit parents of earlier runs are not used now: one delete, as the stale rows of `_load_properties` (D-024).
    Property.objects.filter(model_id=model_pk, given=False, metadata_version=metadata_version).exclude(
        pk__in=list(implicit.values())
    ).delete()


def _link_denorm_props(
    dataset: Dataset,
    prop_meta: struct.Property,
    model_pk: int,
    prop_pk: int,
    metadata_version: Version,
    *,
    model_uuid: str,
    legacy_props: dict[str, int],
    implicit: dict[str, int],
) -> None:
    """Links the derived property `prop_pk` to its parent. A parent with no element row is implicit (spec 6.2, D-024)."""
    parent_prop = prop_meta.name.rsplit(".", 1)[0]
    parent_rows = _current_rows(
        metadata_version, PropertyElement, PropertyElement.objects.filter(model_uuid=model_uuid, name=parent_prop)
    )
    if parent_rows and (parent_pk := _legacy_pk(parent_rows[0], metadata_version, legacy_props, Property)):
        Property.objects.filter(pk=prop_pk).update(property_id=parent_pk)
        return

    if parent_prop not in implicit:
        parent = Property.objects.create(model_id=model_pk, given=False, metadata_version=metadata_version)
        implicit[parent_prop] = parent.pk
        meta = struct.Property(id=str(uuid.uuid4()), name=parent_prop)
        _create_or_update_metadata(dataset, meta, parent, metadata_version=metadata_version)
        if "." in meta.name:
            _link_denorm_props(
                dataset,
                meta,
                model_pk,
                parent.pk,
                metadata_version,
                model_uuid=model_uuid,
                legacy_props=legacy_props,
                implicit=implicit,
            )

    Property.objects.filter(pk=prop_pk).update(property_id=implicit[parent_prop])


def _check_uri(meta: struct.Metadata, uri: str, version: Version, owner_uuid: str):
    if uri and "://" not in uri and ":" not in uri:
        if hasattr(meta, "errors"):
            meta.errors.append(_(f'Neteisingas uri "{uri}" formatas.'))
    elif ":" in uri and "://" not in uri:
        prefix, name = uri.split(":")
        # The prefixes of the structure ("") and of the dataset (its header uuid), in `version` (spec 6.2).
        if not _current_rows(
            version, PrefixElement, PrefixElement.objects.filter(name=prefix, owner_uuid__in=("", owner_uuid))
        ):
            if hasattr(meta, "errors"):
                meta.errors.append(_(f'Prefiksas "{prefix}" duomenų ištekliuje neegzistuoja.'))


RQL_SAFE_CHARS = "()[]<>=!*,:@'\"/.-_~"


def build_rql_query(params, exclude=(), skip_prefixes=()):
    parts = []
    for key, val in params.items():
        if key in exclude or any(key.startswith(prefix) for prefix in skip_prefixes):
            continue
        if val == "":
            parts.append(quote(key, safe=RQL_SAFE_CHARS))
        else:
            parts.append(f"{quote(key, safe=RQL_SAFE_CHARS)}={quote(val, safe=RQL_SAFE_CHARS)}")
    return "&".join(parts)


def get_data_from_spinta(model: Union[Model, str], uuid: str = None, query: str = "", timeout: int = 30):
    if uuid:
        url = f"{SPINTA_SERVER_URL}/{model}/{uuid}/?{query}"
    else:
        url = f"{SPINTA_SERVER_URL}/{model}/?{query}"
    try:
        res = requests.get(url, timeout=timeout)
    except requests.ReadTimeout:
        return {"errors": [gettext("Nepavyko gauti duomenų iš Saugyklos per nustatytą laiką")]}
    except requests.RequestException:
        logger.exception("Failed to fetch data from Spinta: %s", url)
        return {"errors": [gettext("Nepavyko gauti duomenų iš Saugyklos")]}

    try:
        data = json.loads(res.content)
        return data
    except JSONDecodeError:
        logger.exception("Invalid JSON response from Spinta: %s", url)
        return {"errors": [gettext("Gautas neteisingas duomenų formatas iš Saugyklos")]}


async def get_data_from_spinta_async(model: Union[Model, str], uuid: str = None, query: str = "", timeout: int = 30):
    if uuid:
        url = f"{SPINTA_SERVER_URL}/{model}/{uuid}/?{query}"
    else:
        url = f"{SPINTA_SERVER_URL}/{model}/?{query}"
    try:
        res = requests.get(url, timeout=timeout)
    except requests.ReadTimeout:
        return {"errors": [gettext("Nepavyko gauti duomenų iš Saugyklos per nustatytą laiką")]}
    except requests.RequestException:
        logger.exception("Failed to fetch data from Spinta: %s", url)
        return {"errors": [gettext("Nepavyko gauti duomenų iš Saugyklos")]}

    try:
        data = json.loads(res.content)
        return data
    except JSONDecodeError:
        logger.exception("Invalid JSON response from Spinta: %s", url)
        return {"errors": [gettext("Gautas neteisingas duomenų formatas iš Saugyklos")]}


def _parse_access(value: str):
    access = None
    if value:
        if value == "private":
            access = structure_access.PRIVATE
        elif value == "protected":
            access = structure_access.PROTECTED
        elif value == "public":
            access = structure_access.PUBLIC
        elif value == "open":
            access = structure_access.OPEN
    return access


def _parse_visibility(value: str) -> int:
    visibility_mapper = {
        "private": structure_access.PRIVATE,
        "protected": structure_access.PROTECTED,
        "package": structure_access.PACKAGE,
        "public": structure_access.VISIBILITY_PUBLIC,
    }
    return visibility_mapper.get(value)


@lru_cache(maxsize=64)
def _get_status(value: str) -> Status | None:
    if value:
        return Status.objects.filter(codename=value).first()
    return Status.objects.filter(is_default=True).first()


def get_model_name(dataset: Dataset, name: str) -> str:
    if name.startswith("/"):
        return name[1:]
    elif not dataset or not dataset.name:
        return name
    else:
        return "/".join(
            [
                dataset.name,
                name,
            ]
        )


DATASET = [
    "id",
    "dataset",
    "resource",
    "base",
    "model",
    "property",
    "type",
    "ref",
    "source",
    "source.type",
    "prepare",
    "origin",
    "count",
    "level",
    "status",
    "visibility",
    "access",
    "uri",
    "eli",
    "title",
    "description",
]


def datasets_to_tabular(dataset: Dataset, version: Version | None = None, language: str | None = None) -> Generator:
    """The table of `dataset` in `language`, the UI language by default (the oracle of the Manifest, spec 6.8)."""
    if dataset.current_structure:
        yield from _prefixes_to_tabular(dataset.current_structure, separator=True, version=version)
    dependent_models = dataset.get_dependent_models(version=version)
    if dependent_models:
        yield from _dependent_models_to_tabular(dependent_models, language)
    yield from _dataset_to_tabular(dataset, separator=True, version=version, language=language)


def _legacy_model_pks(dependent_models: list) -> dict[tuple[int, str], int]:
    """The legacy `Model` pk of each dependent model, by (version, element uuid): the export's legacy row (task 36)."""
    keys = {(dep["child_version_id"], dep["child_element_uuid"]) for dep in dependent_models}
    if not keys:
        return {}
    rows = Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(Model),
        metadata_version_id__in={version_id for version_id, _ in keys},
        uuid__in={uuid_ for _, uuid_ in keys},
    ).values_list("metadata_version_id", "uuid", "object_id")
    return {(version_id, uuid_): object_id for version_id, uuid_, object_id in rows if (version_id, uuid_) in keys}


def _dependent_models_to_tabular(dependent_models: list, language: str | None = None) -> Generator:
    """
    Render dependent (child) models in tabular format.
    """
    if not dependent_models:
        return

    child_model_ids = set(_legacy_model_pks(dependent_models).values())
    models = (
        Model.objects.filter(pk__in=child_model_ids)
        .select_related("dataset", "metadata_version", "base")
        .prefetch_related("metadata", "property_list__property__metadata", "base__metadata")
    )

    def _pick_metadata(meta_qs: QuerySet[Metadata], version: Version | None) -> Metadata | None:
        if version is None:
            return meta_qs.first()
        return meta_qs.filter(metadata_version=version).first()

    models_by_dataset: dict[int, dict] = {}
    dependent_model_ids: set[int] = set()
    for model in models:
        meta = _pick_metadata(model.metadata.all(), model.metadata_version)
        if not meta:
            logger.warning(
                "Missing metadata for dependent model (model_id=%s, dataset_id=%s, metadata_version_id=%s).",
                model.id,
                model.dataset_id,
                model.metadata_version_id,
            )
            continue
        dependent_model_ids.add(model.id)

        dataset = model.dataset
        dataset_meta = _pick_metadata(dataset.metadata.all(), model.metadata_version)
        dataset_name = dataset_meta.name if dataset_meta else ""
        if (
            dataset_meta
            and model.metadata_version
            and model.metadata_version.status != VersionStatus.DRAFT
            and model.metadata_version.major is not None
        ):
            dataset_name = f"{dataset_meta.name}/{model.metadata_version.major}"

        prop_names = set()
        prop_list_qs = model.property_list.all()
        if model.metadata_version is not None:
            prop_list_qs = prop_list_qs.filter(metadata_version=model.metadata_version)

        for prop_list_item in prop_list_qs:
            prop_meta_qs = prop_list_item.property.metadata.all()
            if model.metadata_version is not None:
                prop_meta_qs = prop_meta_qs.filter(metadata_version=model.metadata_version)
            if prop_meta := prop_meta_qs.first():
                prop_names.add(prop_meta.name)

        dataset_bucket = models_by_dataset.setdefault(
            dataset.id,
            {
                "dataset": dataset,
                "dataset_meta": dataset_meta,
                "dataset_name": dataset_name,
                "models": [],
            },
        )
        if dataset_bucket["dataset_meta"] is None and dataset_meta is not None:
            dataset_bucket["dataset_meta"] = dataset_meta
            dataset_bucket["dataset_name"] = dataset_name

        dataset_bucket["models"].append(
            {
                "model": model,
                "meta": meta,
                "prop_names": prop_names,
            }
        )

    def _dataset_sort_key(entry: dict) -> str:
        dataset_name = entry["dataset_name"] or entry["dataset"].name or ""
        return dataset_name

    def _model_sort_key(entry: dict) -> tuple[int, str]:
        meta = entry["meta"]
        order = meta.order if meta.order is not None else 0
        return (order, meta.name)

    def _parse_ref_keys(ref_value: str | None) -> list[str]:
        if not ref_value:
            return []
        return [key.strip() for key in ref_value.split(",") if key.strip()]

    def _yield_pk_properties(target_model: Model, target_meta: Metadata, version: Version | None) -> Generator:
        prop_filter = {"model": target_model, "given": True}
        if version is not None:
            prop_filter["metadata_version"] = version
        pk_props = Property.objects.filter(**prop_filter).prefetch_related("metadata")
        pk_prop_meta_by_name = {}
        for prop in pk_props:
            prop_meta_qs = prop.metadata.all()
            if version is not None:
                prop_meta_qs = prop_meta_qs.filter(metadata_version=version)
            if prop_meta := prop_meta_qs.first():
                pk_prop_meta_by_name[prop_meta.name] = (prop, prop_meta)

        for ref_key in _parse_ref_keys(target_meta.ref):
            if ref_key in pk_prop_meta_by_name:
                prop, prop_meta = pk_prop_meta_by_name[ref_key]
                yield to_row(
                    DATASET,
                    {
                        "id": prop_meta.uuid,
                        "property": prop_meta.name,
                        "type": get_type_repr(prop_meta),
                        "level": prop_meta.level_given,
                        "access": _get_access(prop_meta.access),
                        "uri": prop_meta.uri,
                        "title": prop_meta.title,
                        "description": prop_meta.description,
                        "source": prop_meta.source,
                        "prepare": spinta_adapter.canonical_expression(prop_meta.prepare),
                        "ref": _prop_ref_to_tabular(prop, prop_meta),
                        "status": _get_title(prop_meta.status),
                        "visibility": _get_visibility(prop_meta.visibility),
                        "eli": prop_meta.eli,
                        "count": prop_meta.count,
                    },
                )

    sorted_datasets = sorted(models_by_dataset.values(), key=_dataset_sort_key)
    for dataset_index, dataset_entry in enumerate(sorted_datasets):
        dataset = dataset_entry["dataset"]
        dataset_meta = dataset_entry["dataset_meta"]

        if dataset_meta:
            if lang := language or get_language():
                dataset.set_current_language(lang)
            yield to_row(
                DATASET,
                {
                    "id": dataset_meta.uuid,
                    "dataset": dataset_entry["dataset_name"],
                    "level": dataset_meta.level_given,
                    "access": _get_access(dataset_meta.access),
                    "title": dataset.title,
                    "description": dataset.description,
                },
            )

        rendered_model_ids: set[int] = set()
        base_models: list[dict] = []
        for model_entry in dataset_entry["models"]:
            base = model_entry["model"].base.model if model_entry["model"].base else None
            if base and base.id not in dependent_model_ids:
                base_meta = _pick_metadata(base.metadata.all(), base.metadata_version)
                if base_meta:
                    base_models.append(
                        {
                            "model": base,
                            "meta": base_meta,
                            "prop_names": set(),
                        }
                    )

        for base_entry in sorted(base_models, key=_model_sort_key):
            base_model = base_entry["model"]
            base_meta = base_entry["meta"]
            if base_model.id in rendered_model_ids:
                continue
            yield to_row(
                DATASET,
                {
                    "id": base_meta.uuid,
                    "model": _to_relative_model_name(base_meta.name, dataset),
                    "level": base_meta.level_given,
                    "access": _get_access(base_meta.access),
                    "title": base_meta.title,
                    "description": base_meta.description,
                    "uri": base_meta.uri,
                    "source": base_meta.source,
                    "status": _get_title(base_meta.status),
                    "visibility": _get_visibility(base_meta.visibility),
                    "count": base_meta.count,
                    "eli": base_meta.eli,
                    "prepare": spinta_adapter.canonical_expression(base_meta.prepare),
                    "ref": base_meta.ref or "",
                },
            )
            yield from _yield_pk_properties(base_model, base_meta, base_model.metadata_version)
            rendered_model_ids.add(base_model.id)

        current_base_key: tuple[int, int | None] | None = None
        for model_entry in sorted(dataset_entry["models"], key=_model_sort_key):
            model = model_entry["model"]
            meta = model_entry["meta"]
            if model.id in rendered_model_ids:
                continue
            next_base_key = None
            if model.base:
                base_version_id = model.metadata_version_id or model.base.metadata_version_id
                next_base_key = (model.base.id, base_version_id)
            if next_base_key != current_base_key:
                if current_base_key is not None:
                    yield from _end_marker("base")
                if model.base:
                    base_version = model.metadata_version or model.base.metadata_version
                    yield from _base_to_tabular(model.base, version=base_version)
                current_base_key = next_base_key
            yield to_row(
                DATASET,
                {
                    "id": meta.uuid,
                    "model": _to_relative_model_name(meta.name, dataset),
                    "level": meta.level_given,
                    "access": _get_access(meta.access),
                    "title": meta.title,
                    "description": meta.description,
                    "uri": meta.uri,
                    "source": meta.source,
                    "status": _get_title(meta.status),
                    "visibility": _get_visibility(meta.visibility),
                    "count": meta.count,
                    "eli": meta.eli,
                    "prepare": spinta_adapter.canonical_expression(meta.prepare),
                    "ref": meta.ref or "",
                },
            )
            yield from _yield_pk_properties(model, meta, model.metadata_version)
        if current_base_key is not None and dataset_index < len(sorted_datasets) - 1:
            yield from _end_marker("base")


def to_row(keys, values) -> Dict:
    return {k: values.get(k) for k in keys}


def _end_marker(name):
    yield to_row(DATASET, {name: "/"})


def _prefixes_to_tabular(obj: models.Model, separator: bool = False, version: Version | None = None) -> Generator:
    ct = ContentType.objects.get_for_model(obj)
    prefix_filter = {"content_type": ct, "object_id": obj.pk}
    metadata_queryset = Metadata.objects.all()

    if version is not None:
        prefix_filter["metadata_version"] = version
        metadata_queryset = metadata_queryset.filter(metadata_version=version)

    prefixes = (
        Prefix.objects.filter(**prefix_filter)
        .prefetch_related(Prefetch("metadata", queryset=metadata_queryset.order_by("order")))
        .order_by("metadata__order")
    )

    first = True
    for prefix in prefixes:
        if meta := prefix.metadata.first():
            yield to_row(
                DATASET,
                {
                    "id": meta.uuid,
                    "type": "prefix" if first else "",
                    "ref": meta.name,
                    "uri": meta.uri,
                    "title": meta.title,
                    "description": meta.description,
                },
            )
            first = False

    if separator and prefixes:
        yield to_row(DATASET, {})


def _dataset_to_tabular(
    dataset: Dataset, separator: bool = False, version: Version | None = None, language: str | None = None
) -> Generator:
    if lang := language or get_language():
        dataset.set_current_language(lang)
    meta_query = dataset.metadata.all()
    if version is not None:
        meta_query = meta_query.filter(metadata_version=version)
    if meta := meta_query.first():
        dataset_name = meta.name
        if version is not None and version.status != VersionStatus.DRAFT and version.major is not None:
            dataset_name = f"{meta.name}/{version.major}"
        yield to_row(
            DATASET,
            {
                "id": meta.uuid,
                "dataset": dataset_name,
                "level": meta.level_given,
                "access": _get_access(meta.access),
                "title": dataset.title,
                "description": dataset.description,
            },
        )
    yield from _prefixes_to_tabular(dataset, separator=separator, version=version)
    yield from _enums_to_tabular(dataset, separator=separator, version=version)
    yield from _params_to_tabular(dataset, separator=separator, version=version)
    yield from _dataset_resources_to_tabular(dataset, version=version, language=language)
    yield from _models_to_tabular(dataset, separator=separator, version=version, language=language)


def _dataset_resources_to_tabular(
    dataset: Dataset, version: Version | None = None, language: str | None = None
) -> Generator:
    distribution_filter = {"dataset": dataset, "model__isnull": True}
    model_filter = {"dataset": dataset, "distribution__isnull": False}
    metadata_queryset = Metadata.objects.all()
    if version is not None:
        distribution_filter["metadata_version"] = version
        model_filter["metadata__metadata_version"] = version
        metadata_queryset = metadata_queryset.filter(metadata_version=version)
    distributions = (
        DatasetDistribution.objects.filter(**distribution_filter)
        .prefetch_related(Prefetch("metadata", queryset=metadata_queryset.order_by("order")))
        .order_by("metadata__order")
    )
    distributions_with_models = set(Model.objects.filter(**model_filter).values_list("distribution_id", flat=True))
    for distribution in distributions:
        if distribution.pk not in distributions_with_models:
            yield from _resource_to_tabular(distribution, version=version, language=language)


def _enums_to_tabular(obj: models.Model, separator: bool = False, version: Version | None = None) -> Generator:
    ct = ContentType.objects.get_for_model(obj)
    enum_filter = {"content_type": ct, "object_id": obj.pk}
    metadata_queryset = Metadata.objects.all()
    enum_item_filter = {}

    if version is not None:
        enum_filter["metadata_version"] = version
        metadata_queryset = metadata_queryset.filter(metadata_version=version)
        enum_item_filter["metadata_version"] = version

    enum_item_queryset = EnumItem.objects.filter(**enum_item_filter).prefetch_related(
        Prefetch("metadata", queryset=metadata_queryset.order_by("order"))
    )
    enums = Enum.objects.filter(**enum_filter).prefetch_related(Prefetch("enumitem_set", queryset=enum_item_queryset))
    for enum in enums:
        first = True
        enum_items = list(enum.enumitem_set.all())
        for item in enum_items:
            if meta := item.metadata.first():
                yield to_row(
                    DATASET,
                    {
                        "id": meta.uuid,
                        "type": "enum" if first else "",
                        "ref": enum.name if (first and not isinstance(obj, Property)) else "",
                        "source": meta.source,
                        "prepare": spinta_adapter.canonical_expression(meta.prepare),
                        "level": meta.level_given,
                        "access": _get_access(meta.access),
                        "title": meta.title,
                        "description": meta.description,
                        "status": _get_title(meta.status),
                        "visibility": _get_visibility(meta.visibility),
                        "eli": meta.eli,
                        "count": meta.count,
                    },
                )
                first = False

    if separator and enums:
        yield to_row(DATASET, {})


def _params_to_tabular(
    obj: models.Model | Dataset | DatasetDistribution, separator: bool = False, version: Version | None = None
) -> Generator:
    ct = ContentType.objects.get_for_model(obj)
    param_filter = {"content_type": ct, "object_id": obj.pk}
    metadata_queryset = Metadata.objects.all()
    param_item_filter = {}

    if version is not None:
        param_filter["metadata_version"] = version
        metadata_queryset = metadata_queryset.filter(metadata_version=version)
        param_item_filter["metadata_version"] = version

    param_item_queryset = ParamItem.objects.filter(**param_item_filter).prefetch_related(
        Prefetch("metadata", queryset=metadata_queryset.order_by("order"))
    )

    params = Param.objects.filter(**param_filter).prefetch_related(
        Prefetch("paramitem_set", queryset=param_item_queryset)
    )

    for param in params:
        first = True
        param_items = list(param.paramitem_set.all())
        for item in param_items:
            if meta := item.metadata.first():
                yield to_row(
                    DATASET,
                    {
                        "id": meta.uuid,
                        "type": "param" if first else "",
                        "ref": param.name if first else "",
                        "source": meta.source,
                        "prepare": spinta_adapter.canonical_expression(meta.prepare),
                        "access": _get_access(meta.access),
                        "title": meta.title,
                        "description": meta.description,
                        "status": _get_title(meta.status),
                        "visibility": _get_visibility(meta.visibility),
                        "eli": meta.eli,
                        "count": meta.count,
                    },
                )
                first = False

    if separator and params:
        yield to_row(DATASET, {})


def _scopes_to_tabular(model: Model, version: Version | None = None) -> Generator:
    scope_filter = {"model": model}
    metadata_queryset = Metadata.objects.all()
    has_metadata_filter = {"metadata__isnull": False}

    if version is not None:
        scope_filter["metadata_version"] = version
        metadata_queryset = metadata_queryset.filter(metadata_version=version)
        has_metadata_filter = {"metadata__metadata_version": version}

    scopes = (
        ModelScope.objects.filter(**scope_filter, **has_metadata_filter)
        .distinct()
        .prefetch_related(Prefetch("metadata", queryset=metadata_queryset.order_by("order")))
    )

    for scope in scopes:
        meta = scope.metadata.first()
        yield to_row(
            DATASET,
            {
                "id": meta.uuid,
                "type": "scope",
                "ref": meta.ref,
                "prepare": spinta_adapter.canonical_expression(meta.prepare),
                "title": meta.title,
                "description": meta.description,
                "eli": meta.eli,
            },
        )


def _models_to_tabular(
    dataset: Dataset, separator: bool = False, version: Version | None = None, language: str | None = None
) -> Generator:
    model_filter = {"dataset": dataset}
    model_metadata_filter = {}
    property_list_filter = {}
    metadata_queryset = Metadata.objects.all()
    property_metadata_queryset = Metadata.objects.all()
    distribution_metadata_queryset = Metadata.objects.all()
    base_metadata_queryset = Metadata.objects.all()

    if version is not None:
        model_filter["metadata_version"] = version
        model_metadata_filter["metadata_version"] = version
        property_list_filter["metadata_version"] = version
        metadata_queryset = metadata_queryset.filter(metadata_version=version)
        property_metadata_queryset = property_metadata_queryset.filter(metadata_version=version)
        distribution_metadata_queryset = distribution_metadata_queryset.filter(metadata_version=version)
        base_metadata_queryset = base_metadata_queryset.filter(metadata_version=version)

    property_list_queryset = (
        PropertyList.objects.filter(**property_list_filter)
        .select_related("property")
        .prefetch_related(Prefetch("property__metadata", queryset=property_metadata_queryset))
    )

    dataset_models = (
        Model.objects.filter(**model_filter)
        .select_related("distribution", "base")
        .prefetch_related(
            Prefetch("metadata", queryset=metadata_queryset.order_by("order")),
            Prefetch("property_list", queryset=property_list_queryset),
            Prefetch("distribution__metadata", queryset=distribution_metadata_queryset),
            Prefetch("base__metadata", queryset=base_metadata_queryset),
        )
        .order_by("metadata__order")
    )

    resource = None
    base = None
    for model in dataset_models:
        if model.distribution != resource:
            if resource:
                yield from _end_marker("resource")
            if model.distribution:
                yield from _resource_to_tabular(model.distribution, version=version, language=language)
            resource = model.distribution

        if model.base and not base:
            yield from _base_to_tabular(model.base, version=version)
            base = model.base
        elif not model.base and base:
            yield from _end_marker("base")
            base = None

        if meta := model.metadata.first():
            prop_names = set()
            for prop_list_item in model.property_list.all():
                if prop_meta := prop_list_item.property.metadata.first():
                    prop_names.add(prop_meta.name)
            yield to_row(
                DATASET,
                {
                    "id": meta.uuid,
                    "model": _to_relative_model_name(meta.name, dataset),
                    "level": meta.level_given,
                    "access": _get_access(meta.access),
                    "title": meta.title,
                    "description": meta.description,
                    "uri": meta.uri,
                    "source": meta.source,
                    "status": _get_title(meta.status),
                    "visibility": _get_visibility(meta.visibility),
                    "count": meta.count,
                    "eli": meta.eli,
                    "prepare": spinta_adapter.canonical_expression(meta.prepare),
                    "ref": ", ".join(sorted(prop_names)) if prop_names else (meta.ref or ""),
                },
            )

            yield from _comments_to_tabular(model)
            yield from _params_to_tabular(model, version=version)
            yield from _scopes_to_tabular(model, version=version)
            yield from _properties_to_tabular(model, version=version)
            if separator:
                yield to_row(DATASET, {})


def _resource_models_to_tabular(
    resource: DatasetDistribution, separator: bool = False, version: Version | None = None
) -> Generator:
    model_filter = {"distribution": resource, "dataset": resource.dataset}
    model_metadata_filter = {}
    property_list_filter = {}
    metadata_queryset = Metadata.objects.all()
    property_metadata_queryset = Metadata.objects.all()
    distribution_metadata_queryset = Metadata.objects.all()
    base_metadata_queryset = Metadata.objects.all()

    if version is not None:
        model_filter["metadata_version"] = version
        model_metadata_filter["metadata_version"] = version
        property_list_filter["metadata_version"] = version
        metadata_queryset = metadata_queryset.filter(metadata_version=version)
        property_metadata_queryset = property_metadata_queryset.filter(metadata_version=version)
        distribution_metadata_queryset = distribution_metadata_queryset.filter(metadata_version=version)
        base_metadata_queryset = base_metadata_queryset.filter(metadata_version=version)

    property_list_queryset = (
        PropertyList.objects.filter(**property_list_filter)
        .select_related("property")
        .prefetch_related(Prefetch("property__metadata", queryset=property_metadata_queryset))
    )

    resource_models = (
        Model.objects.filter(**model_filter)
        .select_related("base")
        .prefetch_related(
            Prefetch("metadata", queryset=metadata_queryset.order_by("order")),
            Prefetch("property_list", queryset=property_list_queryset),
            Prefetch("distribution__metadata", queryset=distribution_metadata_queryset),
            Prefetch("base__metadata", queryset=base_metadata_queryset),
        )
        .order_by("metadata__order")
    )

    base = None
    for model in resource_models:
        if model.base and not base:
            yield from _base_to_tabular(model.base, version=version)
            base = model.base
        elif not model.base and base:
            yield from _end_marker("base")
            base = None

        if meta := model.metadata.first():
            prop_names = set()
            for prop_list_item in model.property_list.all():
                if prop_meta := prop_list_item.property.metadata.first():
                    prop_names.add(prop_meta.name)

            yield to_row(
                DATASET,
                {
                    "id": meta.uuid,
                    "model": _to_relative_model_name(meta.name, resource.dataset),
                    "level": meta.level_given,
                    "access": _get_access(meta.access),
                    "title": meta.title,
                    "description": meta.description,
                    "uri": meta.uri,
                    "source": meta.source,
                    "prepare": spinta_adapter.canonical_expression(meta.prepare),
                    "ref": ", ".join(sorted(prop_names)) if prop_names else (meta.ref or ""),
                },
            )
            yield from _params_to_tabular(model, version=version)
            yield from _scopes_to_tabular(model, version=version)
            yield from _properties_to_tabular(model, version=version)
            if separator:
                yield to_row(DATASET, {})


def _resource_to_tabular(
    resource: DatasetDistribution, version: Version | None = None, language: str | None = None
) -> Generator:
    if lang := language or get_language():
        resource.set_current_language(lang)
    meta = resource.metadata.first() if version is None else resource.metadata.filter(metadata_version=version).first()
    if meta:
        yield to_row(
            DATASET,
            {
                "id": meta.uuid,
                "resource": meta.name,
                "source": meta.source,
                "prepare": spinta_adapter.canonical_expression(meta.prepare),
                "type": meta.type,
                "ref": meta.ref,
                "level": meta.level_given,
                "access": _get_access(meta.access),
                "title": resource.title,
                "description": resource.description,
            },
        )
        yield from _params_to_tabular(resource)
    yield from _comments_to_tabular(resource)


def _comments_to_tabular(obj: models.Model) -> Generator:
    ct = ContentType.objects.get_for_model(obj)
    comments = Comment.objects.filter(content_type=ct, object_id=obj.pk, type=Comment.STRUCTURE)
    # The manifest order: the database order of the comments is not defined.
    linked = []
    for comment in comments:
        row = comment.structure_row()
        if row is not None and row.current_id is not None:
            linked.append((row, row.current))
    first = True
    for row, element in sorted(linked, key=lambda item: (item[0].index is None, item[0].index or 0, item[0].pk)):
        yield to_row(
            DATASET,
            {
                "id": element.uuid,
                "type": "comment" if first else "",
                "ref": element.ref,
                "source": element.source,
                "prepare": element.prepare,
                "level": element.level_given,
                "status": element.status,
                "visibility": "",
                "access": element.access,
                "uri": element.uri,
                "title": element.safe_translation_getter("title", any_language=True) or "",
                "description": element.safe_translation_getter("description", any_language=True) or "",
            },
        )
        first = False


def _base_to_tabular(base: Base, version: Version | None = None) -> Generator:
    meta_query = base.metadata.all()
    if version is not None:
        meta_query = meta_query.filter(metadata_version=version)
    if meta := meta_query.first():
        yield to_row(
            DATASET,
            {
                "id": meta.uuid,
                "base": _to_relative_model_name(meta.name, meta.dataset),
                "ref": meta.ref,
            },
        )
        yield from _comments_to_tabular(base)


def _properties_to_tabular(model: Model, version: Version | None = None) -> Generator:
    prop_filter = {"model": model, "given": True}
    property_metadata_queryset = Metadata.objects.all()

    if version is not None:
        prop_filter["metadata_version"] = version
        property_metadata_queryset = property_metadata_queryset.filter(metadata_version=version)

    props = (
        Property.objects.filter(**prop_filter)
        .prefetch_related(Prefetch("metadata", queryset=property_metadata_queryset.order_by("order")))
        .order_by("metadata__order", "pk")
    )
    props_list = list(props)
    for prop in props_list:
        if meta := prop.metadata.first():
            yield to_row(
                DATASET,
                {
                    "id": meta.uuid,
                    "property": meta.name,
                    "type": get_type_repr(meta),
                    "level": meta.level_given,
                    "access": _get_access(meta.access),
                    "uri": meta.uri,
                    "title": meta.title,
                    "description": meta.description,
                    "source": meta.source,
                    "prepare": spinta_adapter.canonical_expression(meta.prepare),
                    "ref": _prop_ref_to_tabular(prop, meta),
                    "status": _get_title(meta.status),
                    "visibility": _get_visibility(meta.visibility),
                    "eli": meta.eli,
                    "count": meta.count,
                },
            )

            yield from _comments_to_tabular(prop)
            yield from _enums_to_tabular(prop, version=version)


def _to_relative_model_name(name: str, dataset: Dataset) -> str:
    if dataset.name:
        if name == dataset.name:
            return name
        prefix = dataset.name + "/"
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def _get_access(acess: int) -> str:
    if acess == structure_access.PRIVATE:
        return "private"
    elif acess == structure_access.PROTECTED:
        return "protected"
    elif acess == structure_access.PUBLIC:
        return "public"
    elif acess == structure_access.OPEN:
        return "open"
    return ""


def _get_visibility(visibility: int) -> str:
    if visibility == structure_access.PRIVATE:
        return "private"
    elif visibility == structure_access.PROTECTED:
        return "protected"
    elif visibility == structure_access.PACKAGE:
        return "package"
    elif visibility == structure_access.VISIBILITY_PUBLIC:
        return "public"
    return ""


def _get_title(obj: Status | None) -> str:
    return "" if obj is None else obj.codename


def _prop_ref_to_tabular(prop: Property, meta: Metadata) -> str:
    ref = meta.ref
    if meta.type == "ref":
        ref_model = _to_relative_model_name(meta.ref, meta.dataset)
        ref_props = prop.property_list.values_list("property__metadata__name", flat=True)
        if ref_props:
            ref_props = ", ".join(ref_props)
            ref = f"{ref_model}[{ref_props}]"
        else:
            ref = ref_model
    return ref


def get_srid(type_args):
    srid = None
    if type_args:
        type_args = type_args.split(",")
        type_args = [arg.strip() for arg in type_args]
        if len(type_args) == 1 and type_args[0].isdigit():
            srid = int(type_args[0])
        elif len(type_args) == 2 and type_args[1].isdigit():
            srid = int(type_args[1])
    return srid


def transform_coordinates(point_x, point_y, source_srid, target_srid):
    transformer = Transformer.from_crs(f"EPSG:{source_srid}", f"EPSG:{target_srid}")
    return transformer.transform(point_x, point_y)


def get_allowed_visibilities(
    user: User, dataset: Dataset, model_action: Action, model_class: type[Model | Property | Enum] = Model
) -> set[int]:
    user_role = determine_user_role(user, dataset)
    allowed_visibilities: set[int] = set()

    if model_class == Model:
        acl = MODEL_VISIBILITY_ACL
    elif model_class == Property:
        acl = PROPERTY_VISIBILITY_ACL
    else:
        acl = ENUM_VISIBILITY_ACL

    for (cls, visibility, action), roles in acl.items():
        if cls == model_class and user_role in roles and action == model_action:
            allowed_visibilities.add(visibility)

    return allowed_visibilities


# _MMD_ENCODE and _mermaid_safe are duplicates from Spinta
# If a problem is found with this escaping, it has to be fixed in both places.
_MMD_ENCODE = str.maketrans(
    {
        "#": "#35;",
        "`": "#96;",
        '"': "#34;",
        "{": "#123;",
        "}": "#125;",
        "<": "#60;",
        ">": "#62;",
        "\n": " ",
        "\r": " ",
    }
)


def _mermaid_safe(value: str | None) -> str | None:
    if not value:
        return value
    return value.translate(_MMD_ENCODE)


# _mermaid_id is a duplicate of Spinta's, which class ids and click targets must both use.
def _mermaid_id(name: str) -> str:
    parts = []
    for char in name:
        if char.isascii() and char.isalnum():
            parts.append(char)
        elif char == "_":
            parts.append("_u")
        else:
            parts.append(f"_x{ord(char):x}_")
    return "".join(parts)


def generate_mermaid_diagram(dataset: Dataset, version: Version) -> str:
    from vitrina.structure.manifest_build import structure_csv  # manifest_build imports this module

    context = create_context("cli")

    stream = StringIO(structure_csv(version).decode("utf-8"))
    manifest_path = ManifestPath(type="tabular", path=None, file=stream)
    manifest = _read_and_return_manifest(
        context,
        [manifest_path],
        external=True,
        format_names=False,
        order_by=None,
        rename_duplicates=False,
        verbose=False,
        check_config=False,
    )
    mermaid = write_mermaid_manifest(context, manifest, dataset.name)
    mermaid_click_links = _generate_mermaid_model_click_links(dataset, version)
    return mermaid + "\n" + mermaid_click_links


def _model_click_line(full_name: str, dataset_id: int, version_id: int, base_url: str) -> str:
    path = reverse(
        "model-structure",
        kwargs={"pk": dataset_id, "version_id": version_id, "model": full_name.split("/")[-1]},
    )
    return f'click `{_mermaid_id(full_name)}` href "{base_url}{path}"'


def _generate_mermaid_model_click_links(dataset: Dataset, version: Version) -> str:
    base_url = f"{settings.META_SITE_PROTOCOL}://{settings.META_SITE_DOMAIN}"
    click_lines = [_model_click_line(model.name, dataset.pk, version.pk, base_url) for model in model_elements(version)]

    # Dependent models: the legacy view `dsa_model_dependencies` gives legacy ids only, until task 36 (D-060).
    child_ids = {dependent["child_model_id"] for dependent in dataset.get_dependent_models(version=version)}
    child_ids.discard(None)
    if child_ids:
        children = (
            Model.objects.filter(pk__in=child_ids)
            .select_related("dataset", "metadata_version")
            .prefetch_related("metadata")
        )
        click_lines.extend(
            _model_click_line(child.full_name, child.dataset_id, child.metadata_version_id, base_url)
            for child in children
        )

    return "\n".join(click_lines)
