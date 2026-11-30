"""The rows the structure pages show, read from the element rows of a version (spec 5.9, 6.2; task 35-1-2e).

A row holds the values a page shows, taken from `ModelElement`, the copies on `VersionElement`, and the implied values.
The access and visibility values are on the `Metadata` scale, as the pages compare them.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from vitrina.classifiers.models import Status
from vitrina.structure import AccessType
from vitrina.structure.element_reads import (
    ACCESS_PUBLIC,
    access_level,
    base_model_element,
    element_of,
    model_access,
    prefix_element,
    property_elements,
    visibility_level,
)
from vitrina.structure.models import ModelElement, PropertyElement, Version, VersionElement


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
        return self.element.title

    @property
    def description(self) -> str:
        return self.element.description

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
        """The link of the model's `uri`: a full URL, or a prefix of the version expanded (`Metadata.uri_link`)."""
        if not self.uri:
            return None
        if "://" in self.uri:
            return self.uri
        if ":" in self.uri:
            prefix, name = self.uri.split(":", 1)
            if found := prefix_element(self.version, prefix):
                return f"{found.uri}{name}"
        return None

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
