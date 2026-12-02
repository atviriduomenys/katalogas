"""The rows the structure pages show, read from the element rows of a version (spec 5.9, 6.2; task 35-1-2e).

A row holds the values a page shows, taken from `ModelElement`, the copies on `VersionElement`, and the implied values.
The access and visibility values are on the integer scale (spec 4.0), as the pages compare them.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils.translation import get_language, gettext

from vitrina.classifiers.models import Status
from vitrina.structure import AccessType
from vitrina.structure.element_reads import (
    ACCESS_PUBLIC,
    access_level,
    base_chain,
    base_model_element,
    element_of,
    model_access,
    model_element,
    prefix_element,
    property_element,
    property_elements,
    enum_items,
    props_excluding_base,
    visibility_level,
)
from vitrina.structure.models import (
    DatasetHeader,
    EnumItemElement,
    ModelElement,
    PropertyElement,
    Version,
    VersionElement,
)


MARK_BASE = "base"
MARK_DERIVED = "derived"
# The fields a model and a property take from their base (spec 5.8, Spinta `inherit.py`).
INHERITED_FIELDS = ("title", "description", "uri", "eli", "status", "visibility", "access")


@dataclass(frozen=True)
class Shown:
    """A value of a row as a page shows it (spec 5.9). `mark` is "base" (inherited, see `base_name`/`base_url`), "derived"
    (implied, from Spinta) or None (given). `link` is the link of a `uri`.
    """

    value: Any = None
    mark: str | None = None
    base_name: str | None = None
    base_url: str | None = None
    link: str | None = None


def uri_link(version: Version, uri: str) -> str | None:
    """The link of a `uri`: a full URL, or a prefix of the version expanded (the prefix's `uri_link` rule)."""
    if not uri:
        return None
    if "://" in uri:
        return uri
    if ":" in uri:
        prefix, name = uri.split(":", 1)
        if found := prefix_element(version, prefix):
            return f"{found.uri}{name}"
    return None


def translated(element: Any, field_name: str) -> str:
    """A translated field (`title`, `description`) of an element, "" when it has no translation."""
    return element.safe_translation_getter(field_name, default="") or ""


def implied_text(field_name: str, raw: Any) -> Any:
    """The text of an implied value as a page or a form shows it, None when it has none (spec 5.9).

    A uri is its concept. A translation is its text in the active language, else its first text.
    """
    if field_name == "uri" and isinstance(raw, dict):
        raw = raw.get("concept")
    elif isinstance(raw, dict):
        texts = {language: text for language, text in raw.items() if text not in (None, "")}
        raw = texts.get(get_language()) or next(iter(texts.values()), None)
    return raw or None


def _given_value(element: Any, field_name: str) -> Any:
    if field_name in ("title", "description"):
        return translated(element, field_name)
    return getattr(element, field_name)


def _short(full_name: str) -> str:
    return full_name.split("/")[-1]


def _model_url(version: Version, full_name: str) -> str:
    return reverse(
        "model-structure",
        kwargs={"pk": version.dataset_id, "model": _short(full_name), "version_id": version.pk},
    )


def _scaled(version: Version, field_name: str, raw: Any) -> Shown:
    """The value of `raw` on the page's scale: the integer scale for visibility and access, a `Status` for status."""
    if field_name == "visibility":
        value = visibility_level(raw) if isinstance(raw, str) else raw
    elif field_name == "access":
        value = access_level(raw) if isinstance(raw, str) else raw
    elif field_name == "status":
        value = Status.objects.filter(codename=raw).first() if raw else None
    else:
        value = raw or None
    link = uri_link(version, value) if field_name == "uri" and value else None
    return Shown(value=value, link=link)


def _shown(
    version: Version,
    element: Any,
    implied: dict,
    field_name: str,
    bases: list[tuple[Version, str, ModelElement]],
    name: str | None = None,
) -> Shown:
    """A field of a model (`name` None) or of a property `name` of the model, as the page shows it (spec 5.9, D-005).

    A given value is shown with no mark. An empty one takes the implied value, marked "base model" when the nearest base
    that gives the field is named, and "derived" otherwise. A property looks up the property of each base model with its name,
    and stops at the first base model that does not have it.
    """
    given = _given_value(element, field_name)
    if given:
        return _scaled(version, field_name, given)
    raw = implied_text(field_name, implied.get(field_name))
    if raw is None:
        return Shown()
    base = _given_base(bases, field_name, name)
    if base is None:
        return dataclasses.replace(_scaled(version, field_name, raw), mark=MARK_DERIVED)
    base_version, base_model = base
    return dataclasses.replace(
        _scaled(version, field_name, raw),
        mark=MARK_BASE,
        base_name=_short(base_model.name),
        base_url=_model_url(base_version, base_model.name),
    )


def _given_base(
    bases: list[tuple[Version, str, ModelElement]], field_name: str, name: str | None
) -> tuple[Version, ModelElement] | None:
    """The nearest base model that gives `field_name` (for a property `name`, the base property with that name)."""
    for base_version, base_uuid, base_model in bases:
        element = base_model if name is None else property_element(base_version, base_uuid, name)
        if element is None:
            return None
        if _given_value(element, field_name):
            return base_version, base_model
    return None


def _shown_level(element: Any, implied: dict) -> Shown:
    """The level as the page shows it: the given one, else the implied one, marked "derived" (spec 5.9)."""
    if element.level_given is not None:
        return Shown(value=element.level_given)
    implied_level = implied.get("level")
    if implied_level is None:
        return Shown()
    return Shown(value=implied_level, mark=MARK_DERIVED)


@dataclass(eq=False)
class ModelRow:
    """A model of a version, as the structure pages show it."""

    version: Version
    row: VersionElement
    element: ModelElement
    access: int | None
    base_name: str | None
    base_url: str | None
    status_codename: str
    status_name: str
    _shown: dict = dataclasses.field(default_factory=dict, init=False, repr=False)
    _bases: list | None = dataclasses.field(default=None, init=False, repr=False)

    def __str__(self) -> str:
        return self.element.name

    @property
    def uuid(self) -> str:
        return self.row.uuid

    @property
    def pk(self) -> int:
        return self.element.pk

    @property
    def full_name(self) -> str:
        return self.element.name

    @property
    def name(self) -> str:
        return self.element.name.split("/")[-1]

    @property
    def title(self) -> str:
        return translated(self.element, "title")

    @property
    def description(self) -> str:
        return translated(self.element, "description")

    @property
    def visibility(self) -> int | None:
        return visibility_level(self.element.visibility)

    @property
    def access_display(self) -> str:
        return str(AccessType(self.access).label) if self.access is not None else ""

    @property
    def level_given(self) -> int | None:
        return self.element.level_given

    @property
    def level_implied(self) -> int | None:
        """The level the Manifest derives for the model, shown when no level is given (spec 5.9)."""
        return (self.row.implied or {}).get("level")

    @property
    def eli(self) -> str:
        return self.element.eli

    @property
    def uri(self) -> str:
        return self.element.uri

    @property
    def uri_link(self) -> str | None:
        """The link of the model's `uri`: a full URL, or a prefix of the version expanded (the prefix's `uri_link` rule)."""
        return uri_link(self.version, self.uri)

    def shown(self, field_name: str) -> Shown:
        """A field of the model as the page shows it (spec 5.9, D-005). Access is `access` (max of the properties)."""
        if field_name not in self._shown:
            if self._bases is None:
                self._bases = base_chain(self.version, self.uuid)
            self._shown[field_name] = _shown(
                self.version, self.element, self.row.implied or {}, field_name, self._bases
            )
        return self._shown[field_name]

    @property
    def shown_title(self) -> Shown:
        return self.shown("title")

    @property
    def shown_description(self) -> Shown:
        return self.shown("description")

    @property
    def shown_uri(self) -> Shown:
        return self.shown("uri")

    @property
    def shown_eli(self) -> Shown:
        return self.shown("eli")

    @property
    def shown_status(self) -> Shown:
        return self.shown("status")

    @property
    def shown_visibility(self) -> Shown:
        return self.shown("visibility")

    @property
    def shown_level(self) -> Shown:
        return _shown_level(self.element, self.row.implied or {})

    @property
    def key_names(self) -> list[str]:
        """The keys of the model as its `ref` lists them (spec 6.9)."""
        return [name.strip() for name in self.element.ref.split(",") if name.strip()]

    @property
    def is_parameterized(self) -> bool:
        return self.element.is_parameterized

    @property
    def changed(self) -> bool:
        """True when the model changed against the parent version (its element row has a change kind, spec 6.7)."""
        return self.row.kind is not None

    def get_absolute_url(self) -> str | None:
        if self.name:
            return reverse(
                "model-structure",
                kwargs={"pk": self.version.dataset_id, "model": self.name, "version_id": self.version.pk},
            )
        return None

    def get_data_url(self) -> str | None:
        if self.name:
            return reverse(
                "model-data",
                kwargs={"pk": self.version.dataset_id, "model": self.name, "version_id": self.version.pk},
            )
        return None

    def get_api_url(self) -> str | None:
        if self.name:
            return reverse(
                "getall-api",
                kwargs={"pk": self.version.dataset_id, "version_id": self.version.pk, "model": self.name},
            )
        return None


def _build(version: Version, row: VersionElement, element: ModelElement) -> ModelRow:
    base = base_model_element(version, row.uuid)
    base_name = base_url = None
    if base is not None:
        base_version, _, base_model = base
        base_name = base_model.name.split("/")[-1]
        base_url = reverse(
            "model-structure",
            kwargs={"pk": base_version.dataset_id, "model": base_name, "version_id": base_version.pk},
        )
    status = Status.objects.filter(codename=element.status).first() if element.status else None
    return ModelRow(
        version=version,
        row=row,
        element=element,
        access=model_access(version, row.uuid),
        base_name=base_name,
        base_url=base_url,
        status_codename=element.status,
        status_name=str(status.name) if status else "",
    )


def model_row(version: Version, uuid: str) -> ModelRow | None:
    """The model `uuid` of `version`, None when it is not a current model of the version."""
    row = element_of(version, uuid)
    if row is None or row.element_type_id != ContentType.objects.get_for_model(ModelElement).pk:
        return None
    element = ModelElement.objects.filter(pk=row.current_id).first()
    return _build(version, row, element) if element is not None else None


def model_rows(version: Version) -> list[ModelRow]:
    """The current models of `version`, by full name."""
    rows = VersionElement.objects.filter(
        version=version,
        element_type=ContentType.objects.get_for_model(ModelElement),
        current_id__isnull=False,
    )
    elements = ModelElement.objects.in_bulk([row.current_id for row in rows])
    built = [_build(version, row, elements[row.current_id]) for row in rows if row.current_id in elements]
    return sorted(built, key=lambda model: model.full_name)


def shown_model_rows(version: Version, allowed_visibilities: set[int], *, public_only: bool) -> list[ModelRow]:
    """The models of `version` a user sees: a visibility the user may view (or none), and with `public_only` an access
    of public or open (the highest access of the model's properties, spec 6.9).
    """
    shown = []
    for model in model_rows(version):
        if model.visibility is not None and model.visibility not in allowed_visibilities:
            continue
        if public_only and (model.access is None or model.access < ACCESS_PUBLIC):
            continue
        shown.append(model)
    return shown


def shown_property_row_ids(
    version: Version, model_uuids: list[str], allowed_visibilities: set[int], *, public_only: bool
) -> list[int]:
    """The `VersionElement` pks of the properties of `model_uuids` a user sees (the rows of the dataset history, spec 6.9).

    The visibility rule is the one of the model rows: none, or one the user may view. With `public_only` the access must be
    public or open.
    """
    shown = []
    for model_uuid in model_uuids:
        for prop in property_elements(version, model_uuid):
            visibility = visibility_level(prop.visibility)
            if visibility is not None and visibility not in allowed_visibilities:
                continue
            access = access_level(prop.access)
            if public_only and (access is None or access < ACCESS_PUBLIC):
                continue
            shown.append(prop.pk)
    return list(
        VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(PropertyElement),
            current_id__in=shown,
        ).values_list("pk", flat=True)
    )


def model_row_named(version: Version, name: str) -> ModelRow | None:
    """The model of `version` with the URL key `name` (its short name, as `model_element` takes it), None when absent."""
    element = model_element(version, name)
    if element is None:
        return None
    row = _row_of(version, ModelElement, element)
    return _build(version, row, element) if row is not None else None


def _row_of(version: Version, model: type, element) -> VersionElement | None:
    """The row of `version` that holds the current `element` of its child table."""
    return VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(model), current_id=element.pk
    ).first()


@dataclass(eq=False)
class PropertyRow:
    """A property of a model of a version, as the structure pages show it (spec 5.9, D-005)."""

    version: Version
    row: VersionElement
    element: PropertyElement
    model_uuid: str
    model_name: str
    _shown: dict = dataclasses.field(default_factory=dict, init=False, repr=False)
    _bases: list | None = dataclasses.field(default=None, init=False, repr=False)

    @property
    def uuid(self) -> str:
        return self.row.uuid

    @property
    def pk(self) -> int:
        return self.element.pk

    @property
    def name(self) -> str:
        return self.element.name

    def __str__(self) -> str:
        return self.element.name

    @property
    def title(self) -> str:
        return translated(self.element, "title")

    @property
    def description(self) -> str:
        return translated(self.element, "description")

    @property
    def index(self) -> int | None:
        return self.row.index

    @property
    def type(self) -> str:
        return self.element.type

    @property
    def type_args(self) -> str:
        return self.element.type_args

    @property
    def required(self) -> bool:
        return self.element.required

    @property
    def unique(self) -> bool:
        return self.element.unique

    @property
    def source(self) -> str:
        return self.element.source

    @property
    def ref(self) -> str:
        return self.element.ref

    @property
    def ref_props(self) -> list[str]:
        """The keys of the reference, in order, as `PropertyElement.ref_props` holds them (spec 6.9)."""
        return [name.strip() for name in self.element.ref_props.split(",") if name.strip()]

    @property
    def ref_model(self) -> ModelRow | None:
        """The model the reference names, when it is a model of the version."""
        return model_row_named(self.version, self.element.ref) if self.element.ref else None

    @property
    def changed(self) -> bool:
        return self.row.kind is not None

    @property
    def shown_level(self) -> Shown:
        return _shown_level(self.element, self.row.implied or {})

    def shown(self, field_name: str) -> Shown:
        if field_name not in self._shown:
            if self._bases is None:
                self._bases = base_chain(self.version, self.model_uuid)
            self._shown[field_name] = _shown(
                self.version, self.element, self.row.implied or {}, field_name, self._bases, name=self.name
            )
        return self._shown[field_name]

    @property
    def shown_title(self) -> Shown:
        return self.shown("title")

    @property
    def shown_description(self) -> Shown:
        return self.shown("description")

    @property
    def shown_uri(self) -> Shown:
        return self.shown("uri")

    @property
    def shown_eli(self) -> Shown:
        return self.shown("eli")

    @property
    def shown_status(self) -> Shown:
        return self.shown("status")

    @property
    def shown_visibility(self) -> Shown:
        return self.shown("visibility")

    @property
    def shown_access(self) -> Shown:
        return self.shown("access")

    @property
    def access_display(self) -> str:
        value = self.shown_access.value
        return str(AccessType(value).label) if value is not None else ""

    def get_absolute_url(self) -> str | None:
        if self.model_name and self.name:
            return reverse(
                "property-structure",
                kwargs={
                    "pk": self.version.dataset_id,
                    "model": self.model_name,
                    "prop": self.name,
                    "version_id": self.version.pk,
                },
            )
        return None


def _property_row(version: Version, row: VersionElement, element: PropertyElement, model_name: str) -> PropertyRow:
    return PropertyRow(
        version=version,
        row=row,
        element=element,
        model_uuid=element.model_uuid,
        model_name=model_name,
    )


def property_row(version: Version, model_uuid: str, model_name: str, name: str) -> PropertyRow | None:
    """The property `name` of the model `model_uuid` in `version`, None when the model has no such property."""
    element = property_element(version, model_uuid, name)
    if element is None:
        return None
    row = _row_of(version, PropertyElement, element)
    return _property_row(version, row, element, model_name) if row is not None else None


def property_rows(version: Version, model_uuid: str, model_name: str) -> list[PropertyRow]:
    """The current properties of the model `model_uuid` of `version`, in their order (`VersionElement.index`)."""
    elements = list(property_elements(version, model_uuid))
    rows = {
        row.current_id: row
        for row in VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(PropertyElement),
            current_id__in=[element.pk for element in elements],
        )
    }
    built = [
        _property_row(version, rows[element.pk], element, model_name) for element in elements if element.pk in rows
    ]
    return sorted(built, key=lambda prop: (prop.index is None, prop.index or 0, prop.name))


def shown_property_rows(
    version: Version, model_uuid: str, model_name: str, allowed_visibilities: set[int], *, public_only: bool
) -> list[PropertyRow]:
    """The properties of the model a user sees: a visibility the user may view (or none), and with `public_only` an access
    of public or open (the rule of the property rows of the structure pages, spec 6.9).
    """
    shown = []
    for prop in property_rows(version, model_uuid, model_name):
        visibility = visibility_level(prop.element.visibility)
        if visibility is not None and visibility not in allowed_visibilities:
            continue
        if public_only:
            access = access_level(prop.element.access)
            if access is None or access < ACCESS_PUBLIC:
                continue
        shown.append(prop)
    return shown


def model_props_excluding_base(version: Version, model_uuid: str, props: list[PropertyRow]) -> list[PropertyRow]:
    """The properties of `props` whose names no base of the model has (spec 5.8, the own properties)."""
    own = set(props_excluding_base(version, model_uuid).values_list("pk", flat=True))
    return [prop for prop in props if prop.pk in own]


def base_sections(version: Version, model_uuid: str) -> list[tuple[ModelRow, list[PropertyRow]]]:
    """The models of the base chain of `model_uuid`, nearest first, with their properties (spec 5.8). Not filtered."""
    sections = []
    for base_version, base_uuid, base_model in base_chain(version, model_uuid):
        base_row = model_row(base_version, base_uuid)
        if base_row is None:
            continue
        sections.append((base_row, property_rows(base_version, base_uuid, _short(base_model.name))))
    return sections


@dataclass(eq=False)
class EnumItemRow:
    """An item of the values of a property, as the property page shows it (given values only, spec 6.9)."""

    version: Version
    row: VersionElement
    element: EnumItemElement

    @property
    def pk(self) -> int:
        return self.element.pk

    @property
    def uuid(self) -> str:
        return self.row.uuid

    @property
    def title(self) -> str:
        return translated(self.element, "title")

    @property
    def description(self) -> str:
        return translated(self.element, "description")

    @property
    def prepare(self) -> str:
        return self.element.prepare

    @property
    def source(self) -> str:
        return self.element.source

    @property
    def eli(self) -> str:
        return self.element.eli

    @property
    def shown_visibility(self) -> Shown:
        return _shown(self.version, self.element, self.row.implied or {}, "visibility", [])

    @property
    def shown_status(self) -> Shown:
        return _shown(self.version, self.element, self.row.implied or {}, "status", [])

    @property
    def changed(self) -> bool:
        return self.row.kind is not None


@dataclass(eq=False)
class DatasetHeaderRow:
    """The dataset header of a version, as the structure page shows it (spec 5.9, D-102). It has no base: marks are "derived"."""

    version: Version
    row: VersionElement
    element: DatasetHeader

    def shown(self, field_name: str) -> Shown:
        return _shown(self.version, self.element, self.row.implied or {}, field_name, [])

    @property
    def shown_title(self) -> Shown:
        return self.shown("title")

    @property
    def shown_description(self) -> Shown:
        return self.shown("description")

    @property
    def shown_access(self) -> Shown:
        return self.shown("access")

    @property
    def shown_visibility(self) -> Shown:
        return self.shown("visibility")

    @property
    def shown_status(self) -> Shown:
        return self.shown("status")

    @property
    def shown_eli(self) -> Shown:
        return self.shown("eli")

    @property
    def access_display(self) -> str:
        value = self.shown_access.value
        return str(AccessType(value).label) if value is not None else ""

    @property
    def visibility_display(self) -> str:
        value = self.shown_visibility.value
        return gettext(VISIBILITY_TOOLTIPS[value]) if value in VISIBILITY_TOOLTIPS else ""


VISIBILITY_TOOLTIPS = {
    0: "Metaduomenys nepublikuojami",
    1: "Naudojamas informacinės sistemos (IS) lygmeniu",
    2: "Naudojamas LT lygmeniu",
    3: "Naudojamas EU lygmeniu",
}


def header_row(version: Version) -> DatasetHeaderRow | None:
    """The dataset header row of `version`, None when the version has none."""
    row = VersionElement.objects.filter(
        version=version,
        element_type=ContentType.objects.get_for_model(DatasetHeader),
        current_id__isnull=False,
    ).first()
    if row is None:
        return None
    element = DatasetHeader.objects.filter(pk=row.current_id).first()
    return DatasetHeaderRow(version=version, row=row, element=element) if element is not None else None


def enum_item_rows(version: Version, list_uuid: str, allowed_visibilities: set[int]) -> list[EnumItemRow]:
    """The items of the list `list_uuid` a user sees: a visibility the user may view, or none."""
    elements = list(enum_items(version, list_uuid).order_by("pk"))
    rows = {
        row.current_id: row
        for row in VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(EnumItemElement),
            current_id__in=[element.pk for element in elements],
        )
    }
    shown = []
    for element in elements:
        visibility = visibility_level(element.visibility)
        if visibility is not None and visibility not in allowed_visibilities:
            continue
        if element.pk in rows:
            shown.append(EnumItemRow(version=version, row=rows[element.pk], element=element))
    return sorted(shown, key=lambda item: (item.row.index is None, item.row.index or 0, item.pk))
