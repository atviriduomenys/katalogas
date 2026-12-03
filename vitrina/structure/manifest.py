"""Own rows of a version as a Spinta `simple` document (spec 6.5). No CSV: `datasets_to_tabular` is not used.

Elements are numbered in the order of the CSV that `datasets_to_tabular` writes, so that `copy(doc, "csv")` gives
the same table. The header, the prefixes, the models, the bases, the scopes, the properties, the enum items, the param
items, the resources and the comments are read from `VersionElement`. The index of each such row is the number
written here (spec 6.5, 6.9).
"""

from __future__ import annotations

from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db.models import F

from vitrina.structure import spinta as spinta_adapter
from vitrina.structure.spinta import TRANSLATED
from vitrina.structure.helpers import get_type_repr, translation_map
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
    StructureComment,
    Version,
    VersionElement,
    VersionStatus,
)

# The `manifest` element of the document. Its path is the `source` of the input (exchange 4.1).
SOURCE = "<memory>"
# The `spinta.format` of the document (exchange 4.1).
FORMAT = 1
# The header of the table, in the order of `datasets_to_tabular` (exchange 4.1, `manifest.columns`).
COLUMNS = [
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

# An element that is already in the document: its type and its path.
Ref = tuple[str, str]
MANIFEST: Ref = ("manifest", SOURCE)


def render_manifest(version: Version) -> dict[str, Any]:
    """The own rows of `version` as a `simple` document, with `implied` null and the index kept (6.5)."""
    return _Renderer(version).render()


class _Renderer:
    def __init__(self, version: Version) -> None:
        self.version = version
        # The dataset's name, as its header row has it: the path of the dataset element is built from it.
        self.dataset_name = ""
        self.elements: dict[str, dict[str, dict[str, Any]]] = {}
        self.header_uuid = ""
        self.index = 0
        # The rows read from `VersionElement`, with the index their element has in the document.
        self.indexed: list[tuple[VersionElement, int | None]] = []

    def render(self) -> dict[str, Any]:
        self._prefixes("", MANIFEST)
        dataset = self._dataset()
        self._prefixes(self.header_uuid, dataset)
        self._enums(self.header_uuid, dataset, named=True)
        self._params(self.header_uuid, dataset)
        self._resources_without_models(dataset)
        self._models(dataset)
        doc: dict[str, Any] = {
            "spinta": {"version": spinta_adapter.version(), "format": FORMAT},
            "manifest": {
                SOURCE: {
                    "index": None,
                    "parent": None,
                    "given": None,
                    "implied": None,
                    "errors": [],
                    "type": "simple",
                    "source": SOURCE,
                    "columns": list(COLUMNS),
                }
            },
        }
        doc.update(self.elements)
        if self.version.draft:
            self._store_indexes()
        return doc

    def _store_indexes(self) -> None:
        """Writes the document index of each row read from `VersionElement` (spec 6.5)."""
        changed = []
        for row, index in self.indexed:
            if row.index != index:
                row.index = index
                changed.append(row)
        VersionElement.objects.bulk_update(changed, ["index"])
        # A base that the document does not write, as a model that shares the base of an earlier model, has no index.
        written = [row.pk for row, _index in self.indexed]
        bases = VersionElement.objects.filter(
            version=self.version, element_type=_ct(BaseElement), current_id__isnull=False
        )
        unwritten = list(bases.exclude(pk__in=written).exclude(index=None))
        for row in unwritten:
            row.index = None
        VersionElement.objects.bulk_update(unwritten, ["index"])

    # Elements

    def _add(self, type_: str, path: str, parent: Ref, cells: dict[str, Any]) -> Ref:
        """Add an element with the next index. A repeated path gets a `#n` suffix, so no element is lost."""
        taken = self.elements.setdefault(type_, {})
        path = _unique(path, taken)
        self.index += 1
        if type_ != "comment":
            # Spinta writes an expression in its own form, but a comment body as it is.
            cells = {
                key: spinta_adapter.canonical_expression(value) if key == "prepare" else value
                for key, value in cells.items()
            }
        taken[path] = {
            "index": self.index,
            "parent": {"type": parent[0], "path": parent[1]},
            "given": _given(cells),
            "implied": None,
            "errors": [],
        }
        return (type_, path)

    def _dataset(self) -> Ref:
        row = self._header_row()
        header = row.current
        self.header_uuid = row.uuid
        self.dataset_name = header.name
        name = header.name
        if self.version.status != VersionStatus.DRAFT and self.version.major is not None:
            name = f"{header.name}/{self.version.major}"
        ref = self._add(
            "dataset",
            name,
            MANIFEST,
            {
                "id": header.uuid,
                "level": header.level,
                "access": header.access,
                **_texts(header),
            },
        )
        self.indexed.append((row, self.index))
        return ref

    def _header_row(self) -> VersionElement:
        """The dataset header row of the version (spec 6.2, task 26)."""
        row = VersionElement.objects.filter(
            version=self.version,
            element_type=ContentType.objects.get_for_model(DatasetHeader),
            current_id__isnull=False,
        ).first()
        if row is None:
            raise ValueError(f"Version {self.version.pk} has no dataset header.")
        return row

    def _prefixes(self, owner_uuid: str, owner: Ref) -> None:
        """The prefixes of an owner (the structure, or the dataset header), in index order (spec 6.2, task 32).

        The prefixes are read from `PrefixElement`. A prefix without a name is left out, as Spinta rejects it.
        """
        for row in self._rows(PrefixElement, PrefixElement.objects.filter(owner_uuid=owner_uuid)):
            element = row.current
            if not (element.name or "").strip():
                continue
            self._add(
                "prefix",
                _child(owner, element.name),
                owner,
                {
                    "id": element.uuid,
                    "uri": element.uri,
                    **_texts(element),
                },
            )
            self.indexed.append((row, self.index))

    def _enums(self, owner_uuid: str, owner: Ref, named: bool) -> None:
        """The enum items of an owner (the dataset, or a property), in index order (spec 6.2, task 29).

        The lists and items are read from `EnumElement` and `EnumItemElement`. A dataset's items are named by their list
        (`name/item`). A property's items are not: the table has no name cell for them.
        """
        lists = self._rows(EnumElement, EnumElement.objects.filter(owner_uuid=owner_uuid))
        names = {row.uuid: row.current.name for row in lists}
        # A list is not a row of the document, so its index is null (spec 6.2).
        self.indexed.extend((row, None) for row in lists)
        items = self._rows(EnumItemElement, EnumItemElement.objects.filter(enum_uuid__in=list(names)))
        for row in items:
            element = row.current
            enum_name = names[element.enum_uuid]
            # An item with no `prepare` is named by its source, so two items of a list do not share a path (`#2`).
            item = _escape(spinta_adapter.canonical_expression(element.prepare) or element.source or "")
            path = _child(owner, f"{_escape(enum_name)}/{item}" if named and enum_name else item)
            self._add(
                "enum",
                path,
                owner,
                {
                    "id": element.uuid,
                    "source": element.source,
                    "prepare": element.prepare,
                    "level": element.level_given,
                    "access": element.access,
                    **_texts(element),
                    "status": element.status,
                    "visibility": element.visibility,
                    "eli": element.eli,
                },
            )
            self.indexed.append((row, self.index))

    def _rows(self, model: type, elements: Any) -> list[VersionElement]:
        """The rows of the version whose current variation is one of `elements`, in index order (spec 6.5)."""
        return list(
            VersionElement.objects.filter(
                version=self.version,
                element_type=_ct(model),
                current_id__in=elements.values("pk"),
            ).order_by(F("index").asc(nulls_last=True), "pk")
        )

    def _params(self, owner_uuid: str, owner: Ref) -> None:
        """The param items of an owner (the dataset, a model or a resource), in index order (spec 6.2, task 30).

        The params are read from `ParamElement` and `ParamItemElement`. The first item of a param is its head row, with the
        `param` type, and the others are continuation rows, as the table reads them.
        """
        params = self._rows(ParamElement, ParamElement.objects.filter(owner_uuid=owner_uuid))
        names = {row.uuid: row.current.name for row in params}
        # A param is not a row of the document, so its index is null (spec 6.2).
        self.indexed.extend((row, None) for row in params)
        items = self._rows(ParamItemElement, ParamItemElement.objects.filter(param_uuid__in=list(names)))
        heads: dict[str, Ref] = {}
        continuation: dict[str, int] = {}
        for row in items:
            element = row.current
            cells = {
                "id": element.uuid,
                "source": element.source,
                "prepare": element.prepare,
                "access": element.access,
                **_texts(element),
                "status": element.status,
                "visibility": element.visibility,
                "eli": element.eli,
                "count": element.count,
            }
            if element.param_uuid not in heads:
                # A param keeps its `type` keyword in `given`, as the table reads it (exchange 4.5).
                heads[element.param_uuid] = self._add(
                    "param", _child(owner, names[element.param_uuid]), owner, {"type": "param", **cells}
                )
            else:
                head = heads[element.param_uuid]
                continuation[element.param_uuid] = continuation.get(element.param_uuid, 1) + 1
                self._add("append", f"{head[1]}#{continuation[element.param_uuid]}", head, cells)
            self.indexed.append((row, self.index))

    def _resources_without_models(self, dataset: Ref) -> None:
        """The resource rows that no model of the version is in, in index order (spec 6.5, 6.9)."""
        with_models = {row.current.distribution_uuid for row in self._version_rows(ModelElement)}
        for row in self._version_rows(DistributionElement):
            if row.uuid not in with_models:
                self._resource(row, dataset)

    def _version_rows(self, model: type) -> list[VersionElement]:
        """The current rows of the version whose element kind is `model`, in index order (spec 6.5)."""
        return list(
            VersionElement.objects.filter(
                version=self.version, element_type=_ct(model), current_id__isnull=False
            ).order_by(F("index").asc(nulls_last=True), "pk")
        )

    def _resource(self, row: VersionElement, dataset: Ref) -> Ref:
        """The resource row, with its params and comments (spec 6.2, task 34)."""
        element = row.current
        ref = self._add(
            "resource",
            _child(dataset, element.name),
            dataset,
            {
                "id": element.uuid,
                "source": element.source,
                "prepare": element.prepare,
                "type": element.type,
                "ref": element.ref,
                "level": element.level_given,
                "access": element.access,
                **_texts(element),
            },
        )
        self.indexed.append((row, self.index))
        self._params(row.uuid, ref)
        # Comments hang on the resource's element row.
        self._comments(row.uuid, DistributionElement, ref)
        return ref

    def _resource_row(self, uuid: str) -> VersionElement | None:
        """The resource row of the version whose uuid is `uuid`, or None (spec 6.2, task 34)."""
        return VersionElement.objects.filter(
            version=self.version,
            element_type=_ct(DistributionElement),
            uuid=uuid,
            current_id__isnull=False,
        ).first()

    def _base_row(self, model_uuid: str) -> VersionElement | None:
        """The base row of the model `model_uuid` in the version, if it has one (spec 6.2, task 31)."""
        variations = BaseElement.objects.filter(model_uuid=model_uuid).values("pk")
        rows = VersionElement.objects.filter(
            version=self.version, element_type=_ct(BaseElement), current_id__in=variations
        )
        return rows.order_by(F("index").asc(nulls_last=True), "pk").first()

    def _base(self, row: VersionElement, dataset: Ref) -> Ref:
        """The base row of a model, from `BaseElement`, with its comments (spec 6.2, task 31, 35-0-1)."""
        element = row.current
        ref = self._add(
            "base",
            _child(dataset, _relative(element.name, self.dataset_name)),
            dataset,
            {"id": element.uuid, "ref": element.ref},
        )
        self.indexed.append((row, self.index))
        self._comments(row.uuid, BaseElement, ref)
        return ref

    def _models(self, dataset: Ref) -> None:
        """The model rows of the version, in index order. The content is read from `ModelElement`, the base from
        `BaseElement`, the properties from `PropertyElement`, and the resource is the row of `distribution_uuid`."""
        resource_uuid = ""
        resource_ref = None
        base_key = None
        base_ref = None
        for row in self._version_rows(ModelElement):
            element = row.current
            if element.distribution_uuid != resource_uuid:
                resource_uuid = element.distribution_uuid
                resource_row = self._resource_row(resource_uuid) if resource_uuid else None
                resource_ref = self._resource(resource_row, dataset) if resource_row is not None else None
            base_row = self._base_row(row.uuid)
            key = (base_row.current.name, base_row.current.ref) if base_row is not None else None
            # Consecutive models with the same base share one base row, as the table writes it (spec 6.5).
            if key != base_key:
                base_ref = self._base(base_row, dataset) if base_row is not None else None
                base_key = key

            ref = self._add(
                "model",
                _child(dataset, _relative(element.name, self.dataset_name)),
                dataset,
                {
                    "id": element.uuid,
                    "level": element.level_given,
                    "access": element.access,
                    **_texts(element),
                    "uri": element.uri,
                    "source": element.source,
                    "status": element.status,
                    "visibility": element.visibility,
                    "eli": element.eli,
                    "prepare": element.prepare,
                    "ref": self._model_key(element, row.uuid),
                },
            )
            self.indexed.append((row, self.index))
            # The scope the row is read in: its resource and base, as the reader sets them (4.2).
            if resource_ref is not None:
                self.elements["model"][ref[1]]["resource"] = resource_ref[1]
            if base_ref is not None:
                # The model's `base` key is the path of its base element (spec 6.9).
                self.elements["model"][ref[1]]["base"] = base_ref[1]
            self._comments(row.uuid, ModelElement, ref)
            self._params(row.uuid, ref)
            self._scopes(row.uuid, ref)
            self._properties(ref, row.uuid)

    def _scopes(self, model_uuid: str, model_ref: Ref) -> None:
        """The scope rows of a model, in index order (spec 6.2, task 33). They are read from `ModelScopeElement`."""
        for row in self._rows(ModelScopeElement, ModelScopeElement.objects.filter(model_uuid=model_uuid)):
            element = row.current
            self._add(
                "scope",
                _child(model_ref, element.ref),
                model_ref,
                {
                    "id": element.uuid,
                    "prepare": element.prepare,
                    **_texts(element),
                },
            )
            self.indexed.append((row, self.index))

    def _properties(self, model_ref: Ref, model_uuid: str) -> None:
        """The property rows of the model, in index order. The content and the keys of a reference are read from
        `PropertyElement`, and the enums from their element rows (spec 6.9)."""
        refs: dict[str, Ref] = {}
        for row in self._rows(PropertyElement, PropertyElement.objects.filter(model_uuid=model_uuid)):
            element = row.current
            # A nested property (`contact.name`) is under its parent property (`contact`), as the reader reads it.
            owner = refs.get(element.name.rpartition(".")[0], model_ref) if "." in element.name else model_ref
            ref = self._add(
                "property",
                _child(model_ref, element.name),
                owner,
                {
                    "id": element.uuid,
                    "type": get_type_repr(element),
                    "level": element.level_given,
                    "access": element.access,
                    "uri": element.uri,
                    **_texts(element),
                    "source": element.source,
                    "prepare": element.prepare,
                    "ref": self._prop_ref(element),
                    "status": element.status,
                    "visibility": element.visibility,
                    "eli": element.eli,
                },
            )
            self.indexed.append((row, self.index))
            refs[element.name] = ref
            self._comments(row.uuid, PropertyElement, ref)
            self._enums(row.uuid, ref, named=False)

    def _comments(self, owner_uuid: str, owner_model: type, owner: Ref) -> None:
        """The comments under an element, in index order (spec 6.2, task 35-0-1). They are read from `StructureComment`.

        `visibility` is not stored: the reader gives none to a comment (spec 6.9), so it is not written.
        """
        comments = StructureComment.objects.filter(parent_uuid=owner_uuid, parent_element_type=_ct(owner_model))
        for number, row in enumerate(self._rows(StructureComment, comments), 1):
            element = row.current
            self._add(
                "comment",
                f"{owner[1]}/#{number}",
                owner,
                {
                    "id": element.uuid,
                    "ref": element.ref,
                    "source": element.source,
                    "prepare": element.prepare,
                    "level": element.level_given,
                    "status": element.status,
                    "access": element.access,
                    "uri": element.uri,
                    **_texts(element),
                },
            )
            self.indexed.append((row, self.index))

    # Helpers

    def _model_key(self, element: ModelElement, model_uuid: str) -> str:
        """The `ref` cell of a model: the names in its `ref` that are properties of the model, sorted (spec 6.9).

        The cell as written is kept when none of them is a property of the model.
        """
        props = {
            row.current.name
            for row in self._rows(PropertyElement, PropertyElement.objects.filter(model_uuid=model_uuid))
        }
        keys = [name.strip() for name in element.ref.split(",") if name.strip()]
        return ", ".join(sorted(name for name in keys if name in props)) or (element.ref or "")

    def _prop_ref(self, element: PropertyElement) -> str:
        """The `ref` cell of a property: a reference is `Model[key, ...]`, as the table writes it (spec 6.9)."""
        if element.type != "ref":
            return element.ref
        ref_model = _relative(element.ref, self.dataset_name)
        ref_props = [name.strip() for name in element.ref_props.split(",") if name.strip()]
        if ref_props:
            return f"{ref_model}[{', '.join(ref_props)}]"
        return ref_model


def _texts(obj: Any) -> dict[str, dict[str, str]]:
    """The `title` and `description` maps of an element: the text of each language it has (spec 6.9)."""
    return {name: translation_map(obj, name) for name in TRANSLATED}


def _given(cells: dict[str, Any]) -> dict[str, Any]:
    """The `given` cells of an element: a map for a translated key with a text, a string for the others."""
    given: dict[str, Any] = {}
    for key, value in cells.items():
        if key in TRANSLATED:
            if value:
                given[key] = dict(value)
        elif value not in (None, ""):
            given[key] = str(value)
    return given


def _ct(obj: Any) -> ContentType:
    return ContentType.objects.get_for_model(obj)


def _child(owner: Ref, name: str) -> str:
    """The path of an element named `name` under `owner`. At the manifest, the path is the name."""
    return name if owner[0] == "manifest" else f"{owner[1]}/{name}"


def _relative(name: str, dataset_name: str) -> str:
    """A model or base name without its dataset, as the table writes it."""
    prefix = f"{dataset_name}/"
    if dataset_name and name.startswith(prefix):
        return name[len(prefix) :]
    return name


def _unique(path: str, taken: dict[str, Any]) -> str:
    if path not in taken:
        return path
    number = 2
    while f"{path}#{number}" in taken:
        number += 1
    return f"{path}#{number}"


def _escape(value: str) -> str:
    """A value in a path: `%`, `/` and `#` are escaped, so the path has one segment per name (exchange 4.3)."""
    return value.replace("%", "%25").replace("/", "%2F").replace("#", "%23")
