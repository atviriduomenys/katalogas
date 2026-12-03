"""The structure file, read with Spinta and written into a draft (spec 6.6 steps 2 to 4, 6.3, 6.4, 6.9).

`import_structure_file` reads the bytes with `copy(bytes, format)` through the adapter (`csv`, `xlsx` or `ascii`, D-087),
keeps the rows of the dataset the file is imported to (found by `Dataset.name`, or for an information system by one of
its `is` rows) and ignores the rows of other datasets.
Each own row is matched with a row of the draft: by the element `uuid` in the `id` column when the file has one, else by
its key (owner and name). A match is edited with copy on write (`edit_element`, spec 6.3), so an unchanged element gets no
new variation. A row of the draft that no row of the file matches is deleted. Each dataset that a reference names gets a
`DatasetRelation(DEPENDENCY)` pin.

Kinds read: the dataset header, prefixes, enum lists and items, resources, models, their bases, properties and scopes.
Params and structure comments are not read yet: their rows are left as they are.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from vitrina.datasets.models import Dataset, Relation
from vitrina.orgs.models import WhitelistedCodeName
from vitrina.structure import spinta as spinta_adapter
from vitrina.structure.models import (
    DatasetHeader,
    DistributionElement,
    EnumElement,
    EnumItemElement,
    ModelElement,
    ModelScopeElement,
    PrefixElement,
    PropertyElement,
    Version,
    VersionElement,
)
from vitrina.structure.services import (
    _ensure_draft,
    _get_status,
    _remove_base_rows,
    _remove_comment_rows,
    _remove_param_rows,
    _remove_scope_rows,
    add_element,
    add_relation,
    base_element_values,
    delete_element,
    edit_element,
    end_index,
    enum_uuid,
    ensure_dataset_header,
    lock_manifest,
    store_import_errors,
    write_model_base,
    write_structure_errors,
)

# The order in which the kinds are written: a parent before its children (a model's resource and a property's model
# are written first; an enum list's owner is written before the list).
PHASES = {"dataset": 0, "prefix": 1, "resource": 2, "model": 3, "property": 4, "enum": 5, "scope": 6}

# A `ref` cell of a property: `Model[key, key]` (spec 6.9). The type cell: `type(args) unique required`.
_REF = re.compile(r"^(?P<model>[^\[]*)(?:\[(?P<keys>[^\]]*)\])?$")
_TYPE = re.compile(r"^\s*(?P<type>[^\s(]*)(?:\((?P<args>[^)]*)\))?(?P<flags>.*)$")

logger = logging.getLogger(__name__)


class FileImportError(Exception):
    """The file cannot be read, or it has no rows of the dataset."""


@dataclass(frozen=True)
class FileElement:
    """A row of the dataset in the file, as Spinta reads it."""

    type: str
    path: str
    given: dict[str, str]
    implied: dict[str, Any]
    parent_type: str
    parent_path: str
    index: int
    resource: str | None = None
    base: str | None = None
    in_file: bool = True

    @property
    def id(self) -> str | None:
        return self.given.get("id") or None


def import_structure_file(version: Version, content: bytes, language: str, format: str) -> None:
    """Read `content` into the draft `version`, in one transaction. Refuses a released version (spec 6.6, task 39).

    `language` is the language of the file's texts (spec 6.9), `format` the Spinta format of the bytes. The Manifest is
    marked stale by the writes, and the caller starts its post-processing job.
    """
    _ensure_draft(version)
    elements, messages = read_elements(content, version.dataset, format)
    _check_vocab_block(version)
    with transaction.atomic():
        lock_manifest(version)
        store_import_errors(version, messages)
        _Writer(version, language).write(elements)


def _check_vocab_block(version: Version) -> None:
    """An APROF's own block must be a `vocab` row of its organization (spec 4.7, D-096). Else nothing is written."""
    dataset = version.dataset
    if not dataset.subclass.is_aprof:
        return
    vocab = dataset.organization.whitelisted_names_allowing(WhitelistedCodeName.VOCAB) if dataset.organization else []
    if dataset.name in vocab:
        return
    message = f'The block "{dataset.name}" is not a vocabulary prefix (vocab row) of the organization.'
    with transaction.atomic():
        write_structure_errors(version, [message])
    raise FileImportError(message)


def read_elements(content: bytes, dataset: Dataset, format: str) -> tuple[list[FileElement], list[str]]:
    """The rows of `dataset` in `content` read as `format`, in index order, and the messages of the rows Spinta ignored.

    The rows are read under the file's dataset name (`_file_name`), which is the catalogue name except for an information
    system.
    """
    messages: list[str] = []
    if format == "rdf":
        # Spinta writes the RDF as CSV first, and the CSV is read as any other (D-095).
        content, format = spinta_adapter.rdf_to_csv(content), "csv"
    doc = spinta_adapter.copy(content, format, on_error=lambda error, _raised: messages.append(error["message"]))
    if doc is None:
        raise FileImportError("; ".join(messages) or "The file cannot be read.")
    dataset_name = _file_name(dataset, list(doc.get("dataset", {})))
    # A row belongs to the dataset whose path is its longest prefix, so `a/b` does not take the rows of `a/b/c`.
    dataset_paths = sorted(doc.get("dataset", {}), key=len, reverse=True)
    elements = []
    for type_, rows in doc.items():
        if type_ in spinta_adapter.SECTIONS:
            continue
        for path, row in rows.items():
            if _owner_path(path, dataset_paths) == dataset_name:
                parent = row.get("parent") or {}
                elements.append(
                    FileElement(
                        type=type_,
                        path=path,
                        given=row.get("given") or {},
                        implied=row.get("implied") or {},
                        parent_type=parent.get("type", ""),
                        parent_path=parent.get("path", ""),
                        index=row.get("index") or 0,
                        resource=row.get("resource"),
                        base=row.get("base"),
                        # A row with no `given` is implied only (`x` of `x[]`): the file has no such row.
                        in_file=row.get("given") is not None,
                    )
                )
    if not any(element.type == "dataset" for element in elements):
        raise FileImportError(f'The file has no rows of dataset "{dataset_name}".')
    elements.sort(key=lambda element: (PHASES.get(element.type, len(PHASES)), element.index))
    return elements, messages


def _file_name(dataset: Dataset, names: list[str]) -> str:
    """The name the file's rows are read under. A catalogue name is the name of its dataset. An information system takes
    the one `is` row of its organization that the file names (spec 2.1 step 7, 4.4, R1 to R3)."""
    if not dataset.subclass.is_information_system:
        if not dataset.name:
            raise FileImportError("The dataset has no name, so its rows cannot be found in the file.")
        return dataset.name
    allowed = allowed_is_names(dataset)
    found = [name for name in names if name in allowed]
    if len(found) == 1:
        return found[0]
    if not found:
        listing = ", ".join(f'"{name}"' for name in allowed) or "none, the organization has no is row"
        raise FileImportError(f"The file names no allowed dataset. Allowed names (is rows): {listing}.")
    listing = ", ".join(f'"{name}"' for name in found)
    raise FileImportError(f"The file names more than one allowed dataset: {listing}. Keep one.")


def allowed_is_names(dataset: Dataset) -> list[str]:
    """The `is` rows of the dataset's organization: the names an information system file may use."""
    if dataset.organization is None:
        return []
    return dataset.organization.whitelisted_names_allowing(WhitelistedCodeName.IS)


def dataset_names(content: bytes, format: str) -> list[str]:
    """The names of the datasets in `content` read as `format`, in file order (an export lists its dependencies first)."""
    doc = spinta_adapter.copy(content, format, on_error=lambda _error, _raised: None)
    return list((doc or {}).get("dataset", {}))


def _owner_path(path: str, dataset_paths: list[str]) -> str | None:
    """The path of the dataset a row is in: the longest of `dataset_paths` that is `path` or its prefix."""
    return next((name for name in dataset_paths if path == name or path.startswith(f"{name}/")), None)


def _under(path: str, parent: str) -> str:
    """The name of `path` under `parent`: the path without the parent and its slash."""
    return path[len(parent) + 1 :] if path.startswith(f"{parent}/") else path


def _model_name(dataset_name: str, name: str) -> str:
    """`get_model_name` for the file's dataset name: `/a/M` is absolute, `M` is in the dataset (spec 6.9)."""
    if name.startswith("/"):
        return name[1:]
    return f"{dataset_name}/{name}" if dataset_name else name


def _text(given: dict[str, str], key: str) -> str:
    return given.get(key) or ""


def _status(given: dict[str, str]) -> str:
    """A `status` cell as the element stores it: its codename, or the default status when none is given (as the legacy
    import writes it, so an export keeps the same value)."""
    status = _get_status(_text(given, "status"))
    return status.codename if status else ""


def _prepare(given: dict[str, str]) -> str:
    """A `prepare` cell in the form the export writes it: Spinta's canonical expression (spec 6.9)."""
    return spinta_adapter.canonical_expression(_text(given, "prepare"))


def _int(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _unescape(value: str) -> str:
    """The inverse of the path escape of the render (`%`, `/` and `#`, exchange 4.3)."""
    return value.replace("%2F", "/").replace("%23", "#").replace("%25", "%")


def parse_type(raw: str) -> tuple[str, str, bool, bool]:
    """The type, its arguments, and the `required` and `unique` flags of a `type` cell (spec 6.2)."""
    match = _TYPE.match(raw or "")
    if match is None:
        return raw or "", "", False, False
    flags = match.group("flags").split()
    return match.group("type"), match.group("args") or "", "required" in flags, "unique" in flags


class _Writer:
    """Matches the rows of the file with the draft's rows, and writes the differences (spec 6.3)."""

    def __init__(self, version: Version, language: str) -> None:
        self.version = version
        self.dataset: Dataset = version.dataset
        # The name the file's rows are read under: the dataset path of its header row, set by `write`.
        self.name = ""
        self.language = language
        self.header_uuid = ""
        # The uuid of each written element, by its kind and its path in the file.
        self.uuid_of: dict[tuple[str, str], str] = {}
        # The model that owns a model or a property, by the element's path in the file: (uuid, path).
        self.model_of: dict[str, tuple[str, str]] = {}
        self.bases: dict[str, FileElement] = {}
        # The uuids the file matched or wrote. A draft row that is not in it is removed.
        self.claimed: set[str] = set()
        # The full names of the models that a reference names: each one may need a dependency pin (spec 6.4).
        self.references: list[str] = []
        self._rows_cache: dict[type, list[VersionElement]] = {}
        self._index_cache: dict[type, tuple[dict[str, VersionElement], dict[Any, list[VersionElement]]]] = {}
        self._handlers: dict[str, Callable[[FileElement], None]] = {
            "dataset": self._dataset,
            "prefix": self._prefix,
            "resource": self._resource,
            "model": self._model,
            "property": self._property,
            "enum": self._enum,
            "scope": self._scope,
        }

    def write(self, elements: Iterable[FileElement]) -> None:
        elements = list(elements)
        header_row = next(e for e in elements if e.type == "dataset")
        self.name = header_row.path
        ensure_dataset_header(self.version, header_row.id)
        header = VersionElement.objects.get(
            version=self.version, element_type=_ct(DatasetHeader), current_id__isnull=False
        )
        self.header_uuid = header.uuid
        self.uuid_of[("dataset", self.name)] = header.uuid
        self.bases = {element.path: element for element in elements if element.type == "base"}
        for element in elements:
            if not element.in_file:
                self._implied(element)
            elif handler := self._handlers.get(element.type):
                handler(element)
        self._sweep()
        self._relations()

    # Kinds

    def _implied(self, element: FileElement) -> None:
        """An implied row is not written. A property's children (`x[]` under `x`) belong to the model of `x`."""
        if element.type == "property" and (owner := self.model_of.get(element.parent_path)) is not None:
            self.model_of[element.path] = owner

    def _dataset(self, element: FileElement) -> None:
        edit_element(
            self.version,
            self.header_uuid,
            {"level": _int(element.given.get("level")), "access": _text(element.given, "access")},
        )

    def _prefix(self, element: FileElement) -> None:
        name = _under(element.path, self.name)
        values = {
            "name": name,
            "uri": _text(element.given, "uri"),
            "owner_uuid": self.header_uuid,
            **self._texts(element),
        }
        row = self._match(PrefixElement, element, (self.header_uuid, name))
        self._store(PrefixElement, row, values, element.id)

    def _resource(self, element: FileElement) -> None:
        name = _under(element.path, self.name)
        given = element.given
        values = {
            "name": name,
            "type": _text(given, "type"),
            "ref": _text(given, "ref"),
            "source": _text(given, "source"),
            "prepare": _prepare(given),
            "access": _text(given, "access"),
            "level_given": _int(given.get("level")),
            **self._texts(element),
        }
        row = self._match(DistributionElement, element, name)
        self.uuid_of[("resource", element.path)] = self._store(DistributionElement, row, values, element.id)

    def _model(self, element: FileElement) -> None:
        name = _model_name(self.name, _under(element.path, self.name))
        given = element.given
        resource = self.uuid_of.get(("resource", element.resource), "") if element.resource else ""
        values = {
            "name": name,
            "uri": _text(given, "uri"),
            "ref": _text(given, "ref"),
            "source": _text(given, "source"),
            "prepare": _prepare(given),
            "level_given": _int(given.get("level")),
            "status": _status(given),
            "access": _text(given, "access"),
            "visibility": _text(given, "visibility"),
            "eli": _text(given, "eli"),
            "distribution_uuid": resource,
            **self._texts(element),
        }
        row = self._match(ModelElement, element, name)
        model_uuid = self._store(ModelElement, row, values, element.id)
        self.uuid_of[("model", element.path)] = model_uuid
        self.model_of[element.path] = (model_uuid, element.path)
        self._base(element, model_uuid)

    def _base(self, element: FileElement, model_uuid: str) -> None:
        """The base of a model is the base row named by the model's `base` key (spec 6.2, 6.9)."""
        if not element.base:
            write_model_base(self.version, model_uuid, None, None)
            return
        base = self.bases.get(element.base)
        base_uuid = base.id if base is not None else None
        values = base_element_values(
            name=element.base,
            ref=_text(base.given, "ref") if base is not None else "",
            level_given=base.given.get("level") if base is not None else None,
        )
        write_model_base(self.version, model_uuid, base_uuid, values)
        self.references.append(element.base)

    def _property(self, element: FileElement) -> None:
        if (owner := self.model_of.get(element.parent_path)) is None:
            raise FileImportError(f'The row "{element.path}" has no model row in the file.')
        model_uuid, model_path = owner
        name = _under(element.path, model_path)
        given = element.given
        type_, args, required, unique = parse_type(_text(given, "type"))
        ref, ref_props = self._reference(element, type_)
        values = {
            "name": name,
            "uri": _text(given, "uri"),
            "model_uuid": model_uuid,
            "type": type_,
            "type_args": args,
            "required": required,
            "unique": unique,
            "ref": ref,
            "ref_props": ref_props,
            "source": _text(given, "source"),
            "prepare": _prepare(given),
            "level_given": _int(given.get("level")),
            "status": _status(given),
            "access": _text(given, "access"),
            "visibility": _text(given, "visibility"),
            "eli": _text(given, "eli"),
            **self._texts(element),
        }
        row = self._match(PropertyElement, element, (model_uuid, name))
        self.uuid_of[("property", element.path)] = self._store(PropertyElement, row, values, element.id)
        self.model_of[element.path] = (model_uuid, model_path)

    def _reference(self, element: FileElement, type_: str) -> tuple[str, str]:
        """The `ref` and `ref_props` of a property. A `ref` names a model, and the model is a reference (spec 6.4)."""
        raw = _text(element.given, "ref")
        if type_ != "ref":
            return raw, ""
        found = _REF.match(raw)
        target = found.group("model").strip() if found else raw
        keys = ",".join(key.strip() for key in (found.group("keys") or "").split(",") if key.strip()) if found else ""
        full = element.implied.get("ref_model") or self._full_name(target)
        if full:
            self.references.append(full)
        return full or target, keys

    def _enum(self, element: FileElement) -> None:
        owner = self._parent_uuid(element)
        # The items of a named list are `list/item`; an item of a property, or an unnamed one, is `item`.
        relative = _under(element.path, element.parent_path)
        list_name = _unescape(relative.partition("/")[0]) if "/" in relative else ""
        list_uuid = self._enum_list(owner, list_name)
        given = element.given
        values = {
            "enum_uuid": list_uuid,
            "prepare": _prepare(given),
            "source": _text(given, "source"),
            "level_given": _int(given.get("level")),
            "status": _status(given),
            "access": _text(given, "access"),
            "visibility": _text(given, "visibility"),
            "eli": _text(given, "eli"),
            **self._texts(element),
        }
        row = self._match(EnumItemElement, element, (list_uuid, _item_key(values["prepare"], values["source"])))
        self._store(EnumItemElement, row, values, element.id)

    def _enum_list(self, owner: str, name: str) -> str:
        """The list of `owner` named `name`. Its uuid is derived from the owner and the name (spec 6.2)."""
        list_uuid = enum_uuid(owner, name)
        if list_uuid in self.claimed:
            return list_uuid
        row = self._index(EnumElement)[0].get(list_uuid)
        self._store(EnumElement, row, {"name": name, "owner_uuid": owner}, list_uuid)
        return list_uuid

    def _scope(self, element: FileElement) -> None:
        owner = self._parent_uuid(element)
        ref = _under(element.path, element.parent_path)
        values = {"model_uuid": owner, "ref": ref, "prepare": _prepare(element.given), **self._texts(element)}
        row = self._match(ModelScopeElement, element, (owner, ref))
        self._store(ModelScopeElement, row, values, element.id)

    # Matching and writing

    def _texts(self, element: FileElement) -> dict[str, dict[str, str]]:
        """`title` and `description` in the language of the file (spec 6.9). An empty text removes that language."""
        return {
            "title": {self.language: _text(element.given, "title")},
            "description": {self.language: _text(element.given, "description")},
        }

    def _parent_uuid(self, element: FileElement) -> str:
        """The uuid of the row that holds `element`, written before it (spec 6.2)."""
        if (owner := self.uuid_of.get((element.parent_type, element.parent_path))) is None:
            raise FileImportError(f'The row "{element.path}" has no parent row in the file.')
        return owner

    def _rows(self, model: type) -> list[VersionElement]:
        """The rows of the draft of the kind `model`, current and deleted, read once (for matching and the sweep)."""
        if model not in self._rows_cache:
            self._rows_cache[model] = list(
                VersionElement.objects.filter(version=self.version, element_type=_ct(model))
                .prefetch_related("current", "previous")
                .order_by("pk")
            )
        return self._rows_cache[model]

    def _index(self, model: type) -> tuple[dict[str, VersionElement], dict[Any, list[VersionElement]]]:
        """The rows of the kind `model` by uuid, and by key (`KEYS`), built once."""
        if model not in self._index_cache:
            by_uuid: dict[str, VersionElement] = {}
            by_key: dict[Any, list[VersionElement]] = {}
            # A current row first: a deleted row with the same key is matched only when no current row is.
            for row in sorted(self._rows(model), key=lambda row: row.current_id is None):
                by_uuid.setdefault(row.uuid, row)
                by_key.setdefault(KEYS[model](_element_of(row)), []).append(row)
            self._index_cache[model] = (by_uuid, by_key)
        return self._index_cache[model]

    def _match(self, model: type, element: FileElement, key: Any) -> VersionElement | None:
        """The draft row of `element`: by its uuid when the file has one, else by its key (spec 6.6, step 2).

        A row that an earlier row of the file matched is not matched again.
        """
        by_uuid, by_key = self._index(model)
        if element.id is not None:
            row = by_uuid.get(element.id)
            return row if row is not None and row.uuid not in self.claimed else None
        return next((row for row in by_key.get(key, []) if row.uuid not in self.claimed), None)

    def _store(self, model: type, row: VersionElement | None, values: dict[str, Any], wanted_uuid: str | None) -> str:
        """Adds the element, or edits the matched row (copy on write, spec 6.3). Returns its uuid."""
        if row is None:
            taken = VersionElement.objects.filter(version=self.version, uuid=wanted_uuid or "").exists()
            uuid_ = str(uuid.uuid4()) if not wanted_uuid or taken else wanted_uuid
            add_element(self.version, model, values, element_uuid=uuid_)
        else:
            uuid_ = row.uuid
            # A deleted row is restored at the end of the draft (spec 6.3, D-050).
            edit_element(self.version, uuid_, values, index=end_index(self.version) if row.current_id is None else None)
        self.claimed.add(uuid_)
        return uuid_

    def _sweep(self) -> None:
        """Deletes the draft rows that the file does not have, with what they hold (spec 6.3)."""
        for row in self._unclaimed(PrefixElement):
            if row.current.owner_uuid == self.header_uuid:
                delete_element(self.version, row.uuid)
        for row in self._unclaimed(ModelScopeElement):
            delete_element(self.version, row.uuid)
        for row in self._unclaimed(EnumItemElement):
            delete_element(self.version, row.uuid)
        for row in self._unclaimed(EnumElement):
            if row.current.owner_uuid:
                delete_element(self.version, row.uuid)
        for row in self._unclaimed(PropertyElement):
            _remove_comment_rows(self.version, row.uuid, set())
            delete_element(self.version, row.uuid)
        for row in self._unclaimed(ModelElement):
            _remove_base_rows(self.version, row.uuid)
            _remove_scope_rows(self.version, row.uuid, set())
            _remove_comment_rows(self.version, row.uuid, set())
            _remove_param_rows(self.version, row.uuid, set(), set())
            delete_element(self.version, row.uuid)
        for row in self._unclaimed(DistributionElement):
            _remove_comment_rows(self.version, row.uuid, set())
            _remove_param_rows(self.version, row.uuid, set(), set())
            delete_element(self.version, row.uuid)

    def _unclaimed(self, model: type) -> list[VersionElement]:
        """The current rows of the kind `model` that no row of the file matched."""
        return [row for row in self._rows(model) if row.current_id is not None and row.uuid not in self.claimed]

    def _relations(self) -> None:
        """A pin for each other dataset that a reference names (spec 6.4, D-025, D-063)."""
        targets = {}
        for full in dict.fromkeys(self.references):
            target = _owning_dataset(full)
            if target is not None and target.pk != self.dataset.pk:
                targets.setdefault(target.pk, target)
        if not targets:
            return
        relation = Relation.objects.filter(name=Relation.DEPENDENCY).first()
        if relation is None:
            # The relation types are data, not code: without the dependency type no pin can be made, and the check
            # reports the reference as unresolved.
            logger.warning(
                "No %s relation type: the references of dataset %s get no pin.", Relation.DEPENDENCY, self.dataset.pk
            )
            return
        for target in targets.values():
            add_relation(self.version, relation, target)

    def _full_name(self, name: str) -> str:
        """A model name as the file writes it: `/a/b/Model` is absolute, `Model` is in this dataset (spec 6.9)."""
        if not name:
            return ""
        return _model_name(self.name, name)


# The key of each kind's element: what the file's row is matched by, when it has no uuid (spec 6.6, step 2).
KEYS: dict[type, Callable[[Any], Any]] = {
    PrefixElement: lambda e: (e.owner_uuid, e.name),
    EnumElement: lambda e: (e.owner_uuid, e.name),
    EnumItemElement: lambda e: (e.enum_uuid, _item_key(e.prepare, e.source)),
    DistributionElement: lambda e: e.name,
    ModelElement: lambda e: e.name,
    PropertyElement: lambda e: (e.model_uuid, e.name),
    ModelScopeElement: lambda e: (e.model_uuid, e.ref),
}


def _item_key(prepare: str, source: str) -> str:
    """The key of an enum item: its `prepare`, or its `source` when it has none (as the render names it)."""
    return prepare or source


def _element_of(row: VersionElement) -> Any:
    return row.current if row.current_id is not None else row.previous


def _owning_dataset(full_name: str) -> Dataset | None:
    """The dataset whose name is the longest prefix of `full_name` (a model's name starts with its dataset's name)."""
    parts = full_name.split("/")
    candidates = ["/".join(parts[:size]) for size in range(len(parts) - 1, 0, -1)]
    found = {dataset.name: dataset for dataset in Dataset.objects.filter(name__in=candidates).order_by("pk")}
    for name in candidates:
        if name in found:
            return found[name]
    return None


def _ct(model: type):
    return ContentType.objects.get_for_model(model)
