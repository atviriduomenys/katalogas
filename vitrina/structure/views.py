import csv
import datetime
import logging
import uuid
import json
from io import StringIO
from types import SimpleNamespace
from typing import Any, List
from urllib import parse
from urllib.parse import unquote, urlparse
from flags.decorators import flag_required
from django.utils.decorators import method_decorator

from django.contrib import messages
from django.conf import settings
from django.contrib.auth.mixins import PermissionRequiredMixin, LoginRequiredMixin
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.db import IntegrityError
from django.db import transaction
from django.http import Http404, HttpRequest, JsonResponse, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.urls import reverse
from django.views import View
from django.utils.translation import get_language, gettext_lazy as _
from django.views.generic import TemplateView, CreateView, FormView, UpdateView, DeleteView
from pygments import highlight
from pygments.formatters.html import HtmlFormatter
from pygments.lexers.data import JsonLexer
from pygments.lexers.special import TextLexer
from pygments.styles import get_style_by_name
from reversion import set_comment, set_user, create_revision
from reversion.models import Version
from shapely.wkt import loads
from flags.state import flag_enabled

from vitrina.classifiers.models import Status
from vitrina.datasets.models import Dataset
from vitrina.datasets.mixins import Crumb, DatasetBreadcrumbsMixin
from vitrina.helpers import get_current_domain, email, none_to_string, object_to_none, build_page_title_context
from vitrina.orgs.models import Representative
from vitrina.orgs.services import has_perm, Action
from vitrina.projects.models import Project
from vitrina.resources.models import DatasetDistribution
from vitrina.settings import SPINTA_SERVER_URL
from vitrina.structure.forms import (
    EnumForm,
    EnumNameForm,
    ModelCreateForm,
    ModelUpdateForm,
    PropertyForm,
    ParamForm,
    PublishForm,
    ModelScopeForm,
)
from vitrina.structure.models import (
    Model,
    Property,
    Metadata,
    EnumItem,
    Enum,
    PropertyList,
    Base,
    ParamElement,
    EnumElement,
    EnumItemElement,
    VersionElement,
    VersionStatus,
    UMLDiagram,
    UMLDiagramStatus,
    ModelScope,
    ModelScopeElement,
    PropertyElement,
    ModelElement,
    Manifest,
    ManifestState,
)
from vitrina.structure import access as structure_access
from vitrina.structure.models import Version as _Version
from vitrina.structure.element_reads import (
    enum_element,
    enum_item_element,
    enum_items,
    distribution_uuid,
    nearest_base_properties,
    param_element,
    property_elements,
    property_enum,
    scope_elements,
    scope_element,
    visibility_level,
)
from vitrina.structure.element_reads import base_element
from vitrina.structure.element_rows import (
    ModelRow,
    PropertyRow,
    base_sections,
    enum_item_rows,
    model_props_excluding_base,
    model_row_named,
    property_row,
    shown_model_rows,
    shown_property_row_ids,
    shown_property_rows,
)
from vitrina.structure import spinta as spinta_adapter
from vitrina.structure.manifest_build import ManifestNotExportable, export_csv, ready_manifest, start_manifest_job
from vitrina.structure.services import (
    get_data_from_spinta,
    _get_manifest_datasets_to_process,
    get_model_name,
    get_srid,
    transform_coordinates,
    get_data_from_spinta_async,
    get_allowed_visibilities,
    build_rql_query,
    add_element,
    add_inline_enum_item,
    base_element_values,
    create_draft,
    delete_element,
    delete_param,
    ensure_dataset_header,
    edit_element,
    enum_uuid,
    inline_item_values,
    model_element_values,
    property_element_values,
    release_draft,
    rename_references,
    version_changes,
    write_model_base,
    write_param,
)
from vitrina.datasets.structure import read as read_structure
from vitrina.structure.release_checks import ReleaseBlocked
from vitrina.structure.utils import TYPE_CHECKER_MAP
from vitrina.tasks.models import Task
from spinta.manifests.open_api.helpers import create_openapi_manifest
from spinta.manifests.components import ManifestPath
from vitrina.views import HistoryMixin, PlanMixin, HistoryView

EXCLUDED_COLS = ["_type", "_revision", "_base"]

FORMATS = {
    "csv": "CSV",
    "json": "JSON",
    "rdf": "RDF",
}


logger = logging.getLogger(__name__)


class StructureMixin:
    structure_url = None
    data_url = None
    api_url = None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "structure_url": self.get_structure_url(),
                "data_url": self.get_data_url(),
                "api_url": self.get_api_url(),
            }
        )
        return context

    def get_structure_url(self):
        return self.structure_url

    def get_data_url(self):
        return self.data_url

    def get_api_url(self):
        return self.api_url


def _structure_models(version: _Version | None, user, dataset: Dataset, can_manage: bool) -> list[ModelRow]:
    """The models of `version` the user sees on the dataset page (spec 6.9, the element rows)."""
    if version is None:
        return []
    allowed = get_allowed_visibilities(user, dataset, Action.VIEW)
    return shown_model_rows(version, allowed, public_only=not can_manage)


def _shown_props(version: _Version, user, dataset: Dataset, model: ModelRow, can_manage: bool) -> list[PropertyRow]:
    """The properties of `model` the user sees on its page (spec 6.9, the element rows)."""
    allowed = get_allowed_visibilities(user, dataset, Action.VIEW, model_class=Property)
    return shown_property_rows(version, model.uuid, model.name, allowed, public_only=not can_manage)


def _version_or_404(dataset: Dataset, version_id: str | None) -> _Version:
    """The version of `dataset` with `version_id`. A page that has no version id gets a 404."""
    if version_id is None:
        raise Http404("No version given.")
    return get_object_or_404(_Version, pk=version_id, dataset=dataset)


def _graph_version(dataset: Dataset, version_id: str | None) -> _Version:
    """The version a graph reads (spec 6.9, D-004): the one named by `?version_id=`, else the last of the dataset."""
    if version_id is None:
        version = _Version.objects.filter(dataset=dataset).last()
        if version is None:
            raise Http404("No version given.")
        return version
    if not version_id.isdigit():
        raise Http404("No version given.")
    return get_object_or_404(_Version, pk=int(version_id), dataset=dataset)


class DatasetStructureMixin(StructureMixin):
    dataset: Dataset
    models: List[Model]
    can_manage_structure: bool

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        subclass = self.dataset.subclass
        self.can_manage_structure = has_perm(
            self.request.user,
            Action.INFORMATION_SYSTEM_UPDATE if subclass.is_information_system else Action.STRUCTURE,
            Dataset,
            self.dataset,
        )
        version_id = kwargs.get("version_id")
        if version_id is not None:
            self.metadata_version = get_object_or_404(
                _Version,
                pk=version_id,
                dataset=self.dataset,
            )
        else:
            self.metadata_version = None

        self.models = _structure_models(
            self.metadata_version, self.request.user, self.dataset, self.can_manage_structure
        )
        return super().dispatch(request, *args, **kwargs)

    def get_structure_url(self):
        if self.metadata_version:
            return reverse(
                "dataset-structure",
                kwargs={"pk": self.dataset.pk, "version_id": self.metadata_version.pk},
            )
        else:
            return reverse(
                "dataset-structure-no-version",
                kwargs={
                    "pk": self.dataset.pk,
                },
            )

    def get_data_url(self):
        if self.models and self.models[0].name:
            return reverse(
                "model-data",
                kwargs={
                    "pk": self.dataset.pk,
                    "model": self.models[0].name,
                    "version_id": self.models[0].version.pk,
                },
            )
        return None

    def get_api_url(self):
        return self.models[0].get_api_url() if self.models else None


class DatasetStructureView(
    DatasetBreadcrumbsMixin, PermissionRequiredMixin, HistoryMixin, StructureMixin, PlanMixin, TemplateView
):
    template_name = "vitrina/structure/dataset_structure.html"
    detail_url_name = "dataset-detail"
    history_url_name = "dataset-structure-history"
    plan_url_name = "dataset-plans"
    breadcrumb_title = _("Struktūra")

    object: Dataset
    models: List[Model]
    can_manage_structure: bool

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        subclass = self.object.subclass
        self.can_manage_structure = has_perm(
            self.request.user,
            Action.INFORMATION_SYSTEM_UPDATE if subclass.is_information_system else Action.STRUCTURE,
            Dataset,
            self.object,
        )
        version_id = kwargs.get("version_id")
        if version_id is not None:
            self.metadata_version = get_object_or_404(
                _Version,
                pk=version_id,
                dataset=self.object,
            )
        else:
            self.metadata_version = _Version.objects.filter(dataset=self.object).last()
            if self.metadata_version:
                return redirect(
                    "dataset-structure",
                    pk=self.object.pk,
                    version_id=self.metadata_version.pk,
                )

        if self.metadata_version:
            self.breadcrumb_title = self.metadata_version.title

        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.object)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        structure = dataset.current_structure
        context["publish_button"] = flag_enabled("publish_button", request=self.request)
        context["selected_version"] = self.metadata_version
        context["is_disabled"] = not self.metadata_version.is_draft() if self.metadata_version else True
        context["versions"] = _Version.objects.filter(dataset=dataset).order_by("version")
        context["errors"] = []
        context["manifest"] = None
        context["structure"] = structure
        context["dataset"] = dataset
        context["can_view_members"] = has_perm(
            self.request.user,
            Action.VIEW,
            Representative,
            self.object,
        )
        context["can_manage_structure"] = self.can_manage_structure
        context["export_languages"] = settings.LANGUAGES
        context["export_language"] = get_language() or settings.LANGUAGE_CODE
        context["models"] = self.models
        context["version"] = dataset.dataset_version.filter(deployed__isnull=False).order_by("-deployed").first()
        context["version_id"] = self.metadata_version.pk if self.metadata_version else None
        context["has_structure"] = bool(self.models)
        return context

    def get_structure_url(self):
        if self.metadata_version:
            return reverse(
                "dataset-structure",
                kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk},
            )
        else:
            return reverse(
                "dataset-structure-no-version",
                kwargs={
                    "pk": self.object.pk,
                },
            )

    def get_data_url(self):
        if self.models and self.models[0].name:
            return reverse(
                "model-data",
                kwargs={
                    "pk": self.kwargs.get("pk"),
                    "model": self.models[0].name,
                    "version_id": self.models[0].version.pk,
                },
            )
        return None

    def get_api_url(self):
        return self.models[0].get_api_url() if self.models else None

    def get_history_url(self) -> str:
        if self.metadata_version:
            return reverse(
                "dataset-structure-history",
                kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk},
            )
        else:
            return reverse(
                "dataset-structure-history-no-version",
                kwargs={
                    "pk": self.object.pk,
                },
            )


class ModelStructureView(
    DatasetBreadcrumbsMixin, HistoryMixin, StructureMixin, PlanMixin, PermissionRequiredMixin, TemplateView
):
    template_name = "vitrina/structure/model_structure.html"
    detail_url_name = "dataset-detail"
    history_url_name = "model-history"
    plan_url_name = "dataset-plans"

    object: Dataset
    model: ModelRow
    models: List[ModelRow]
    props: List[PropertyRow]
    can_manage_structure: bool

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.object) and self.model.uuid in {
            model.uuid for model in self.models
        }

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = _version_or_404(self.object, kwargs.get("version_id"))
        self.model = model_row_named(self.metadata_version, kwargs.get("model")) if self.metadata_version else None
        if not self.model:
            raise Http404("No Model matches the given query.")
        allowed_structure_visibilities = get_allowed_visibilities(
            self.request.user, self.object, Action.STRUCTURE, model_class=Model
        )
        self.can_manage_structure = has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object) and (
            self.model.visibility in allowed_structure_visibilities
        )
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        self.props = _shown_props(
            self.metadata_version, self.request.user, self.object, self.model, self.can_manage_structure
        )
        return super().dispatch(request, *args, **kwargs)

    def get_breadcrumbs(self) -> List[Crumb]:
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        crumbs = self.dataset_hierarchy(self.object, include_home=True, make_current=False)
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse("dataset-structure", kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk}),
            )
        )
        crumbs.append(Crumb(title=self.model.title or self.model.name, url=None, is_current=True))
        return crumbs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["dataset"] = self.object
        context["version_id"] = self.metadata_version.pk
        context["model"] = self.model
        context["object"] = self.model
        context["models"] = self.models
        context["props"] = self.props
        context["prop_dict"] = {prop.name: prop for prop in self.props}
        context["props_without_base"] = model_props_excluding_base(self.metadata_version, self.model.uuid, self.props)
        context["base_sections"] = base_sections(self.metadata_version, self.model.uuid)
        context["base_nearest_pks"] = {
            prop.pk for _, prop in nearest_base_properties(self.metadata_version, self.model.uuid).values()
        }
        context["own_prop_names"] = set(
            property_elements(self.metadata_version, self.model.uuid).values_list("name", flat=True)
        )
        context["scopes"] = scope_elements(self.metadata_version, self.model.uuid)
        context["show_scopes"] = True
        context["version_pk"] = self.metadata_version.pk
        context["external_version"] = self.metadata_version.external_version
        context["can_view_members"] = has_perm(
            self.request.user,
            Action.VIEW,
            Representative,
            self.object,
        )
        context["can_manage_structure"] = self.can_manage_structure
        context["is_disabled"] = self.metadata_version is not None and not self.metadata_version.is_draft()
        context["show_props"] = True
        context["page_title"] = build_page_title_context(
            dataset=self.object,
            model=self.model,
            language_code=self.request.LANGUAGE_CODE,
        )
        return context

    def get_structure_url(self):
        return reverse(
            "dataset-structure", kwargs={"pk": self.kwargs.get("pk"), "version_id": self.metadata_version.pk}
        )

    def get_data_url(self):
        if self.model.name:
            return reverse(
                "model-data",
                kwargs={
                    "pk": self.object.pk,
                    "model": self.model.name,
                    "version_id": self.metadata_version.pk,
                },
            )
        return None

    def get_api_url(self):
        return self.model.get_api_url()

    def get_history_url(self):
        if self.model.name:
            return reverse(
                self.history_url_name,
                kwargs={
                    "pk": self.object.pk,
                    "version_id": self.metadata_version.pk,
                    "model": self.model.name,
                },
            )
        return None


WGS84 = 4326


async def get_property_data(request, *args, **kwargs):
    model = kwargs.get("model", "").replace("-", "/")
    prop = kwargs.get("prop", "")
    data = await get_data_from_spinta_async(model, f":summary/{prop}")
    return JsonResponse(data)


class PropertyGraphView(PermissionRequiredMixin, View):
    template_name = "vitrina/structure/property_graph.html"

    object: Dataset
    model: ModelRow
    property: PropertyRow
    models: List[ModelRow]
    props: List[PropertyRow]
    can_manage_structure: bool
    has_enum: bool

    def has_permission(self):
        return self.property.uuid in {prop.uuid for prop in self.props}

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = _graph_version(self.object, request.GET.get("version_id"))
        self.model = model_row_named(self.metadata_version, kwargs.get("model")) if self.metadata_version else None
        if not self.model:
            raise Http404("No Model matches the given query.")
        self.property = property_row(self.metadata_version, self.model.uuid, self.model.name, kwargs.get("prop"))
        if not self.property:
            raise Http404("No Property matches the given query.")
        self.has_enum = property_enum(self.metadata_version, self.property.uuid) is not None
        allowed_visibilities_structure_model = get_allowed_visibilities(
            self.request.user, self.object, Action.STRUCTURE
        )
        self.can_manage_structure = (
            has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object)
            and self.model.visibility in allowed_visibilities_structure_model
        )
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        self.props = _shown_props(
            self.metadata_version, self.request.user, self.object, self.model, self.can_manage_structure
        )
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        context = {}
        data = json.loads(request.POST.get("data", ""))
        context["errors"] = data.get("errors", [])
        data = data.get("_data", [])
        prop_type = self.property.type
        if data:
            if "count" in data[0]:
                data = sorted(data, key=lambda x: x["count"], reverse=True)
            context["data"] = data

            if prop_type == "geometry":
                transformed_data = []
                context["graph_type"] = "map"
                srid = get_srid(self.property.type_args)
                if len(data) > 0:
                    for item in data:
                        centroid = loads(item.get("centroid"))
                        x = centroid.x
                        y = centroid.y
                        if srid != WGS84:
                            x, y = transform_coordinates(centroid.x, centroid.y, srid, WGS84)
                        item["centroid"] = [x, y]
                        transformed_data.append(item)
                context["data"] = transformed_data
                context["source_srid"] = srid
                context["target_srid"] = WGS84
            elif prop_type in ["boolean", "ref"] or (prop_type in ["string", "integer"] and self.has_enum):
                if len(data) > 0:
                    max_count = max([item["count"] for item in data])
                else:
                    max_count = 0
                context["max_count"] = max_count
                context["graph_type"] = "horizontal"
            else:
                x_values = [item["bin"] for item in data]
                y_values = [item["count"] for item in data]
                context["x_values"] = x_values
                context["y_values"] = y_values
                context["x_title"] = self.property.title or self.property.name
                context["y_title"] = _("Kiekis")
                context["graph_type"] = "vertical"

        rendered_template = render_to_string(self.template_name, context)

        return JsonResponse({"rendered_template": rendered_template})


class PropertyStructureView(
    DatasetBreadcrumbsMixin, HistoryMixin, StructureMixin, PlanMixin, PermissionRequiredMixin, TemplateView
):
    template_name = "vitrina/structure/property_structure.html"
    detail_url_name = "dataset-detail"
    history_url_name = "property-history"
    plan_url_name = "dataset-plans"

    object: Dataset
    model: ModelRow
    property: PropertyRow
    models: List[ModelRow]
    props: List[PropertyRow]
    can_manage_structure: bool

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.object) and self.property.uuid in {
            prop.uuid for prop in self.props
        }

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.object)
        self.model = model_row_named(self.metadata_version, kwargs.get("model"))
        if not self.model:
            raise Http404("No Model matches the given query.")
        self.property = property_row(self.metadata_version, self.model.uuid, self.model.name, kwargs.get("prop"))
        if not self.property:
            raise Http404("No Property matches the given query.")
        allowed_structure_visibilities = get_allowed_visibilities(self.request.user, self.object, Action.STRUCTURE)
        self.can_manage_structure = (
            has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object)
            and self.model.visibility in allowed_structure_visibilities
        )
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        self.props = _shown_props(
            self.metadata_version, self.request.user, self.object, self.model, self.can_manage_structure
        )
        return super().dispatch(request, *args, **kwargs)

    def get_breadcrumbs(self) -> List[Crumb]:
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )

        crumbs = self.dataset_hierarchy(self.object, include_home=True, make_current=False)
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse("dataset-structure", kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk}),
            )
        )
        crumbs.append(
            Crumb(
                title=self.model.title or self.model.name,
                url=reverse(
                    "model-structure",
                    kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk, "model": self.model.name},
                ),
            )
        )
        crumbs.append(Crumb(title=self.property.title or self.property.name, url=None, is_current=True))
        return crumbs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["dataset"] = self.object
        context["version_id"] = self.metadata_version
        context["model"] = self.model
        context["models"] = self.models
        context["prop"] = self.property
        context["props"] = self.props
        context["show_props"] = True
        context["scopes"] = scope_elements(self.metadata_version, self.model.uuid)
        context["show_scopes"] = True
        context["version_pk"] = self.metadata_version.pk
        context["can_view_members"] = has_perm(
            self.request.user,
            Action.VIEW,
            Representative,
            self.object,
        )
        context["can_manage_structure"] = self.can_manage_structure
        context["is_disabled"] = self.metadata_version is not None and not self.metadata_version.is_draft()
        context["allowed_enum_types"] = TYPE_CHECKER_MAP.keys()

        allowed_enum_visibilities = get_allowed_visibilities(
            self.request.user, self.object, Action.VIEW, model_class=Enum
        )
        enum_list = property_enum(self.metadata_version, self.property.uuid)
        context["enum_items"] = (
            enum_item_rows(self.metadata_version, enum_list.uuid, allowed_enum_visibilities) if enum_list else []
        )

        if self.property.type and (
            (self.property.type == "string" and enum_list is not None)
            or (self.property.type == "geometry" and get_srid(self.property.type_args))
            or self.property.type
            in [
                "boolean",
                "integer",
                "number",
                "datetime",
                "date",
                "time",
                "money",
                "ref",
            ]
        ):
            context["has_graph"] = True
        context["page_title"] = build_page_title_context(
            dataset=self.object,
            model=self.model,
            prop=self.property,
            language_code=self.request.LANGUAGE_CODE,
        )
        return context

    def get_structure_url(self):
        return reverse(
            "dataset-structure", kwargs={"pk": self.kwargs.get("pk"), "version_id": self.metadata_version.pk}
        )

    def get_data_url(self):
        if self.model.name:
            return reverse(
                "model-data",
                kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk, "model": self.model.name},
            )
        return None

    def get_api_url(self):
        return self.model.get_api_url()

    def get_history_url(self):
        if self.model.name and self.property.name:
            return reverse(
                self.history_url_name,
                kwargs={
                    "pk": self.object.pk,
                    "model": self.model.name,
                    "prop": self.property.name,
                    "version_id": self.metadata_version.pk,
                },
            )
        return None


async def get_model_data(request, *args, **kwargs):
    model = kwargs.get("model", "").replace("-", "/")
    query = build_rql_query(request.GET)
    query = f"limit(100)&{query}" if query else "limit(100)"
    data = await get_data_from_spinta_async(model, query=query)
    return JsonResponse(data)


class ModelDataTableView(PermissionRequiredMixin, View):
    template_name = "vitrina/structure/model_data_table.html"

    object: Dataset
    model: ModelRow
    models: List[ModelRow]
    props: List[PropertyRow]
    can_manage_structure: bool

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.object) and self.model.uuid in {
            model.uuid for model in self.models
        }

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.object)
        self.model = model_row_named(self.metadata_version, kwargs.get("model"))
        if not self.model:
            raise Http404("No Model matches the given query.")

        allowed_visibilities_structure = get_allowed_visibilities(self.request.user, self.object, Action.STRUCTURE)
        self.can_manage_structure = (
            has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object)
            and self.model.visibility in allowed_visibilities_structure
        )
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        self.props = _shown_props(
            self.metadata_version, self.request.user, self.object, self.model, self.can_manage_structure
        )

        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        context = {"dataset": self.object, "model": self.model, "version_id": self.metadata_version.pk}
        tags = []
        select = "select(*)"
        selected_cols = []
        query = self.request.POST.get("query", "")
        if query:
            query = unquote(query)
            query = parse.urlsplit(query).query.split("&")
            for param in query:
                if "=" in param:
                    key, val = param.split("=", 1)
                else:
                    key, val = param, ""

                if key.startswith("select("):
                    select = key
                    cols = select.replace("select(", "").replace(")", "")
                    selected_cols = cols.split(",")
                    selected_cols = [col.strip() for col in selected_cols]
                else:
                    if val == "":
                        tags.append(key)
                    else:
                        tag = f"{key}={val}"
                        tags.append(tag)

        data = json.loads(request.POST.get("data", ""))
        data_count = 0
        if data.get("errors"):
            context["errors"] = data.get("errors")
        else:
            context["properties"] = {prop.name: prop for prop in self.props}
            all_props = set(property_elements(self.metadata_version, self.model.uuid).values_list("name", flat=True))
            exclude = all_props - context["properties"].keys()
            exclude.update(EXCLUDED_COLS)

            context["data"] = data.get("_data") or []
            data_count = len(context["data"])
            if context["data"]:
                context["headers"] = [col for col in context["data"][0].keys() if col not in exclude]
            elif selected_cols:
                context["headers"] = selected_cols
            else:
                _data = get_data_from_spinta(self.model, query="limit(1)")
                _data = _data.get("_data")
                if _data:
                    context["headers"] = [col for col in _data[0].keys() if col not in exclude]
                else:
                    headers = ["_id"]
                    headers.extend(context["properties"].keys())
                    context["headers"] = headers
            context["excluded_cols"] = exclude
            context["formats"] = FORMATS
            context["tags"] = tags
            context["select"] = select
            context["selected_cols"] = selected_cols or context["headers"]
            context["can_manage"] = context["can_manage"] = self.can_manage_structure = has_perm(
                self.request.user, Action.STRUCTURE, Dataset, self.object
            ) and (self.model.visibility in get_allowed_visibilities(self.request.user, self.object, Action.STRUCTURE))

            context["dataset_id"] = self.object.id
            context["is_dev_features_enabled"] = settings.IS_DEV_FEATURES_ENABLED

        rendered_template = render_to_string(self.template_name, context)

        return JsonResponse({"rendered_template": rendered_template, "data_count": data_count})


async def get_model_data_count(request, *args, **kwargs):
    model = kwargs.get("model", "").replace("-", "/")
    count_query = build_rql_query(request.GET, skip_prefixes=("select(", "sort("))
    count_query = f"count()&{count_query}" if count_query else "count()"

    total_count = 0
    path = f"{model}/?{count_query}"

    if not cache.get(path):
        count_data = await get_data_from_spinta_async(model, query=count_query)
        count_data = count_data.get("_data")
        if count_data and count_data[0].get("count()"):
            total_count = count_data[0].get("count()")

        total_count_saved = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        cache.set(path, total_count, timeout=86400)
        cache.set(path + "_saved", total_count_saved, timeout=86400)
    else:
        total_count = cache.get(path)
        total_count_saved = cache.get(path + "_saved")

    return JsonResponse({"total_count": total_count, "total_count_saved": total_count_saved})


class ModelDataView(
    DatasetBreadcrumbsMixin, HistoryMixin, StructureMixin, PlanMixin, PermissionRequiredMixin, TemplateView
):
    template_name = "vitrina/structure/model_data.html"
    detail_url_name = "dataset-detail"
    history_url_name = "model-history"
    plan_url_name = "dataset-plans"

    object: Dataset
    model: ModelRow
    models: List[ModelRow]
    props: List[PropertyRow]
    can_manage_structure: bool

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.object) and self.model.uuid in {
            model.uuid for model in self.models
        }

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.object)
        self.model = model_row_named(self.metadata_version, kwargs.get("model"))
        if not self.model:
            raise Http404("No Model matches the given query.")

        allowed_visibilities_structure = get_allowed_visibilities(self.request.user, self.object, Action.STRUCTURE)
        self.can_manage_structure = (
            has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object)
            and self.model.visibility in allowed_visibilities_structure
        )
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        self.props = _shown_props(
            self.metadata_version, self.request.user, self.object, self.model, self.can_manage_structure
        )

        return super().dispatch(request, *args, **kwargs)

    def _build_spinta_download_url(self, request: HttpRequest, fmt: str) -> str:
        url = f"{SPINTA_SERVER_URL}/{self.model}/:format/{fmt}"
        query = build_rql_query(request.GET, exclude=("format",))
        if query:
            url = f"{url}?{query}"
        return url

    def get(self, request, *args, **kwargs):
        fmt = request.GET.get("format")
        if fmt not in FORMATS:
            return super().get(request, *args, **kwargs)

        url = self._build_spinta_download_url(request, fmt)
        allowed_hosts = {urlparse(SPINTA_SERVER_URL).hostname}
        if not url_has_allowed_host_and_scheme(url, allowed_hosts=allowed_hosts, require_https=True):
            return super().get(request, *args, **kwargs)

        return HttpResponseRedirect(url)

    def get_breadcrumbs(self) -> List[Crumb]:
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        crumbs = self.dataset_hierarchy(self.object, include_home=True)
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse("dataset-structure", kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk}),
            )
        )
        crumbs.append(
            Crumb(
                title=self.model.title or self.model.name,
                url=reverse(
                    "model-structure",
                    kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk, "model": self.model.name},
                ),
            )
        )
        crumbs.append(Crumb(title=_("Duomenys"), url=None, is_current=True))
        return crumbs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["is_data"] = True
        context["dataset"] = self.object
        context["model"] = self.model
        context["models"] = self.models
        context["version_id"] = self.metadata_version.pk
        context["can_view_members"] = has_perm(
            self.request.user,
            Action.VIEW,
            Representative,
            self.object,
        )
        return context

    def get_structure_url(self):
        if self.model.name:
            return reverse(
                "model-structure",
                kwargs={
                    "pk": self.object.pk,
                    "model": self.model.name,
                    "version_id": self.metadata_version.pk,
                },
            )
        return None

    def get_data_url(self):
        if self.model.name:
            return reverse(
                "model-data",
                kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk, "model": self.model.name},
            )
        return None

    def get_api_url(self):
        url = self.model.get_api_url()
        if url:
            query = build_rql_query(self.request.GET)
            if query:
                url = f"{url}?{query}"
        return url

    def get_history_url(self):
        if self.model.name:
            return reverse(
                self.history_url_name,
                kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk, "model": self.model.name},
            )
        return None


async def get_object_data(request, *args, **kwargs):
    model = kwargs.get("model", "").replace("-", "/")
    object_uuid = kwargs.get("uuid", "")
    data = await get_data_from_spinta_async(model, uuid=object_uuid)
    return JsonResponse(data)


class ObjectDataTableView(DatasetBreadcrumbsMixin, PermissionRequiredMixin, View):
    template_name = "vitrina/structure/object_data_table.html"

    object: Dataset
    model: ModelRow
    models: List[ModelRow]
    props: List[PropertyRow]
    can_manage_structure: bool

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.object) and self.model.uuid in {
            model.uuid for model in self.models
        }

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.object)
        self.model = model_row_named(self.metadata_version, kwargs.get("model"))
        if not self.model:
            raise Http404("No Model matches the given query.")

        allowed_visibilities_structure = get_allowed_visibilities(self.request.user, self.object, Action.STRUCTURE)
        self.can_manage_structure = (
            has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object)
            and self.model.visibility in allowed_visibilities_structure
        )
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        self.props = _shown_props(
            self.metadata_version, self.request.user, self.object, self.model, self.can_manage_structure
        )

        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        context = {
            "request": request,
            "dataset": self.object,
            "model": self.model,
            "version_id": self.metadata_version.pk,
        }
        data = json.loads(request.POST.get("data", ""))
        if data.get("errors"):
            context["errors"] = data.get("errors")
        else:
            context["properties"] = {prop.name: prop for prop in self.props}
            all_props = set(property_elements(self.metadata_version, self.model.uuid).values_list("name", flat=True))
            exclude = all_props - context["properties"].keys()
            exclude.update(EXCLUDED_COLS)

            context["data"] = data
            context["headers"] = [col for col in data.keys()]
            context["excluded_cols"] = exclude

        rendered_template = render_to_string(self.template_name, context)

        return JsonResponse({"rendered_template": rendered_template})


class ObjectDataView(
    DatasetBreadcrumbsMixin, HistoryMixin, StructureMixin, PlanMixin, PermissionRequiredMixin, TemplateView
):
    template_name = "vitrina/structure/object_data.html"
    detail_url_name = "dataset-detail"
    history_url_name = "model-history"
    plan_url_name = "dataset-plans"

    object: Dataset
    model: ModelRow
    models: List[ModelRow]
    props: List[PropertyRow]
    can_manage_structure: bool

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.object) and self.model.uuid in {
            model.uuid for model in self.models
        }

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.object)
        self.model = model_row_named(self.metadata_version, kwargs.get("model"))
        if not self.model:
            raise Http404("No Model matches the given query.")

        allowed_visibilities_structure = get_allowed_visibilities(self.request.user, self.object, Action.STRUCTURE)
        self.can_manage_structure = (
            has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object)
            and self.model.visibility in allowed_visibilities_structure
        )
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        self.props = _shown_props(
            self.metadata_version, self.request.user, self.object, self.model, self.can_manage_structure
        )

        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["is_data"] = True
        context["dataset"] = self.object
        context["model"] = self.model
        context["models"] = self.models
        context["object_id"] = self.kwargs.get("uuid")
        context["can_view_members"] = has_perm(
            self.request.user,
            Action.VIEW,
            Representative,
            self.object,
        )
        return context

    def get_structure_url(self):
        if self.model.name:
            return reverse(
                "model-structure",
                kwargs={
                    "pk": self.object.pk,
                    "model": self.model.name,
                    "version_id": self.metadata_version.pk,
                },
            )
        return None

    def get_data_url(self):
        if self.model.name:
            return reverse(
                "model-data",
                kwargs={
                    "pk": self.object.pk,
                    "model": self.model.name,
                    "version_id": self.metadata_version.pk,
                },
            )
        return None

    def get_api_url(self):
        if self.model.name:
            return reverse(
                "getone-api",
                kwargs={
                    "pk": self.object.pk,
                    "model": self.model.name,
                    "uuid": self.kwargs.get("uuid"),
                    "version_id": self.metadata_version.pk,
                },
            )
        return None

    def get_history_url(self):
        if self.model.name:
            return reverse(
                self.history_url_name,
                kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk, "model": self.model.name},
            )
        return None


class ApiView(DatasetBreadcrumbsMixin, HistoryMixin, StructureMixin, PlanMixin, PermissionRequiredMixin, TemplateView):
    template_name = "vitrina/structure/api.html"
    detail_url_name = "dataset-detail"
    history_url_name = "model-history"
    plan_url_name = "dataset-plans"

    object: Dataset
    model: ModelRow
    models: List[ModelRow]
    can_manage_structure: bool

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.object) and self.model.uuid in {
            model.uuid for model in self.models
        }

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.object)
        self.model = model_row_named(self.metadata_version, kwargs.get("model"))
        if not self.model:
            raise Http404("No Model matches the given query.")

        allowed_visibilities_structure = get_allowed_visibilities(self.request.user, self.object, Action.STRUCTURE)
        self.can_manage_structure = (
            has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object)
            and self.model.visibility in allowed_visibilities_structure
        )
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )

        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["is_api"] = True
        context["dataset"] = self.object
        context["model"] = self.model
        context["models"] = self.models
        context["can_view_members"] = has_perm(
            self.request.user,
            Action.VIEW,
            Representative,
            self.object,
        )

        query = self.get_query()
        query_params = build_rql_query(self.request.GET)
        context["query_params"] = query_params

        url = f"{query}?{query_params}" if query_params else query
        context["tabs"] = {
            "http": {
                "name": "HTTP",
                "query": highlight(url, TextLexer(), HtmlFormatter()),
            },
            "httpie": {
                "name": "HTTPie",
                "query": highlight(
                    'http GET "%s"' % url.replace("\\", r"\\").replace('"', r"\""),
                    TextLexer(),
                    HtmlFormatter(),
                ),
            },
            "curl": {
                "name": "curl",
                "query": highlight(
                    'curl "%s"' % url.replace("\\", r"\\").replace('"', r"\"").replace(" ", "%20"),
                    TextLexer(),
                    HtmlFormatter(),
                ),
            },
        }

        return context

    def get_structure_url(self):
        if self.model.name:
            return reverse(
                "model-structure",
                kwargs={
                    "pk": self.object.pk,
                    "model": self.model.name,
                    "version_id": self.metadata_version.pk,
                },
            )
        return None

    def get_data_url(self):
        query_params = build_rql_query(self.request.GET)

        if self.model.name:
            return "%s%s" % (
                reverse(
                    "model-data",
                    kwargs={
                        "pk": self.object.pk,
                        "model": self.model.name,
                        "version_id": self.metadata_version.pk,
                    },
                ),
                f"?{query_params}" if query_params else "",
            )
        return None

    def get_api_url(self):
        return self.model.get_api_url()

    def get_history_url(self):
        if self.model.name:
            return reverse(
                self.history_url_name,
                kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk, "model": self.model.name},
            )
        return None

    def get_query(self):
        raise NotImplementedError


class GetAllApiView(ApiView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        query = context["query_params"]
        if query:
            query = f"{query}&limit(1)"
        else:
            query = "limit(1)"
        data = get_data_from_spinta(self.model, query=query)
        context["response"] = highlight(
            json.dumps(data, indent=2, ensure_ascii=False),
            JsonLexer(),
            HtmlFormatter(style=get_style_by_name("borland"), noclasses=True),
        )

        if self.model.name:
            uuid = None
            if data.get("_data") and data.get("_data")[0].get("_id"):
                uuid = data.get("_data")[0].get("_id")
            else:
                # Try to get data again without filters
                data = get_data_from_spinta(self.model, query="limit(1)")
                if data.get("_data"):
                    uuid = data.get("_data")[0].get("_id")

            context["actions"] = {
                "getall": "%s%s"
                % (
                    reverse("getall-api", args=[self.object.pk, self.metadata_version.pk, self.model.name]),
                    f"?{context['query_params']}" if context["query_params"] else "",
                ),
                "getone": reverse("getone-api", args=[self.object.pk, self.metadata_version.pk, self.model.name, uuid]),
                "changes": reverse("changes-api", args=[self.object.pk, self.metadata_version.pk, self.model.name]),
            }

        return context

    def get_breadcrumbs(self) -> List[Crumb]:
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        crumbs = super().dataset_hierarchy(self.object, include_home=True, make_current=False)
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse("dataset-structure", kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk}),
            )
        )
        crumbs.append(
            Crumb(
                title=self.model.title or self.model.name,
                url=reverse(
                    "model-structure",
                    kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk, "model": self.model.name},
                ),
            )
        )
        crumbs.append(Crumb(title=_("API: visi įrašai"), url=None, is_current=True))
        return crumbs

    def get_query(self):
        return f"{SPINTA_SERVER_URL}/{self.model}"


class GetOneApiView(ApiView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        query = context["query_params"]
        if self.kwargs.get("uuid") != "None":
            data = get_data_from_spinta(self.model, self.kwargs.get("uuid"), query=query)
        else:
            data = {}
        context["response"] = highlight(
            json.dumps(data, indent=2, ensure_ascii=False),
            JsonLexer(),
            HtmlFormatter(style=get_style_by_name("borland"), noclasses=True),
        )

        if self.model.name:
            context["actions"] = {
                "getall": reverse("getall-api", args=[self.object.pk, self.metadata_version.pk, self.model.name]),
                "getone": reverse(
                    "getone-api",
                    args=[self.object.pk, self.metadata_version.pk, self.model.name, self.kwargs.get("uuid")],
                ),
                "changes": reverse("changes-api", args=[self.object.pk, self.metadata_version.pk, self.model.name]),
            }

        return context

    def get_query(self):
        return f"{SPINTA_SERVER_URL}/{self.model}/{self.kwargs.get('uuid')}"

    def get_data_url(self):
        if self.model.name:
            return reverse(
                "object-data",
                kwargs={
                    "pk": self.object.pk,
                    "model": self.model.name,
                    "uuid": self.kwargs.get("uuid"),
                    "version_id": self.metadata_version.pk,
                },
            )
        return None

    def get_breadcrumbs(self) -> List[Crumb]:
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        crumbs = super().dataset_hierarchy(self.object, include_home=True, make_current=False)
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse("dataset-structure", kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk}),
            )
        )
        crumbs.append(
            Crumb(
                title=self.model.title or self.model.name,
                url=reverse(
                    "model-structure",
                    kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk, "model": self.model.name},
                ),
            )
        )
        crumbs.append(Crumb(title=_("API: visi įrašai"), url=None, is_current=True))
        return crumbs


class ChangesApiView(ApiView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        query = context["query_params"]
        if query:
            query = f"{query}&limit(1)"
        else:
            query = "limit(1)"
        data = get_data_from_spinta(self.model, ":changes", query=query)
        context["response"] = highlight(
            json.dumps(data, indent=2, ensure_ascii=False),
            JsonLexer(),
            HtmlFormatter(style=get_style_by_name("borland"), noclasses=True),
        )

        if self.model.name:
            uuid = None
            if data.get("_data") and data.get("_data")[0].get("_id"):
                uuid = data.get("_data")[0].get("_id")
            else:
                # Try to get data again without filters
                data = get_data_from_spinta(self.model, query="limit(1)")
                if data.get("_data"):
                    uuid = data.get("_data")[0].get("_id")

            context["actions"] = {
                "getall": reverse("getall-api", args=[self.object.pk, self.metadata_version.pk, self.model.name]),
                "getone": reverse("getone-api", args=[self.object.pk, self.metadata_version.pk, self.model.name, uuid]),
                "changes": reverse("changes-api", args=[self.object.pk, self.metadata_version.pk, self.model.name]),
            }

        return context

    def get_query(self):
        return f"{SPINTA_SERVER_URL}/{self.model}/:changes"

    def get_breadcrumbs(self) -> List[Crumb]:
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        crumbs = super().dataset_hierarchy(self.object, include_home=True, make_current=False)
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse("dataset-structure", kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk}),
            )
        )
        crumbs.append(
            Crumb(
                title=self.model.title or self.model.name,
                url=reverse(
                    "model-structure",
                    kwargs={"pk": self.object.pk, "version_id": self.metadata_version.pk, "model": self.model.name},
                ),
            )
        )
        crumbs.append(Crumb(title=_("API: visi įrašai"), url=None, is_current=True))
        return crumbs


def _manifest_status_redirect(request: HttpRequest, version: _Version) -> HttpResponseRedirect:
    """Send the request to the status page of the Manifest job, which resumes this request after it is done (6.5)."""
    status_url = reverse("version-manifest-status", kwargs={"pk": version.dataset_id, "version_id": version.pk})
    return redirect(f"{status_url}?{urlencode({'next': request.get_full_path()})}")


def _not_exportable(exc: ManifestNotExportable) -> HttpResponse:
    return HttpResponse(str(exc), status=409, content_type="text/plain; charset=utf-8")


def _export_language(request: HttpRequest) -> str | None:
    """The language of an export (spec 6.9): the `language` parameter, or the UI language. None when it is not one of
    the application's languages."""
    language = request.GET.get("language") or get_language() or settings.LANGUAGE_CODE
    return language if language in spinta_adapter.languages() else None


def _invalid_language() -> HttpResponse:
    return HttpResponseBadRequest("Unknown language.", content_type="text/plain; charset=utf-8")


class DatasetStructureExportView(DatasetStructureMixin, PermissionRequiredMixin, View):
    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def get(self, request, *args, **kwargs):
        language = _export_language(request)
        if language is None:
            return _invalid_language()
        version = self.metadata_version or self.dataset.latest_version()
        manifest = ready_manifest(version)
        if manifest is None:
            return _manifest_status_redirect(request, version)

        filename = (
            f"dsa_manifest_draft_{language}.csv"
            if version.status == VersionStatus.DRAFT
            else f"dsa_manifest_{version.external_version}_{language}.csv"
            if version
            else f"dsa_manifest_{language}.csv"
        )

        try:
            content = export_csv(manifest.document, language)
        except ManifestNotExportable as exc:
            return _not_exportable(exc)
        response = HttpResponse(content, content_type="text/csv")
        response["Content-Disposition"] = f"attachment; filename={filename}"
        return response


class DatasetStructureExportOpenAPIView(DatasetStructureMixin, PermissionRequiredMixin, View):
    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def get(self, request, *args, **kwargs):
        language = _export_language(request)
        if language is None:
            return _invalid_language()
        version = self.metadata_version or self.dataset.latest_version()
        manifest = ready_manifest(version)
        if manifest is None:
            return _manifest_status_redirect(request, version)

        try:
            manifest_stream = StringIO(export_csv(manifest.document, language).decode("utf-8"))
        except ManifestNotExportable as exc:
            return _not_exportable(exc)
        main_dataset_name = self._get_main_dataset_name(manifest_stream, self.dataset)

        manifest_stream.seek(0)
        manifest_path = ManifestPath(file=self._prepare_for_openapi(manifest_stream))

        openapi_spec = create_openapi_manifest(
            manifest_path,
            main_dataset_name=main_dataset_name,
            api_version=version.external_version or "draft",
        )

        response = JsonResponse(openapi_spec, json_dumps_params={"indent": 2, "ensure_ascii": False})
        response["Content-Disposition"] = "attachment; filename=manifest.json"
        return response

    def _prepare_for_openapi(self, manifest_stream: StringIO) -> StringIO:
        """
        Remove scope rows, which spinta's OpenAPI generator doesn't know, and treat an empty visibility
        as public, because spinta leaves out metadata with an empty visibility.
        """
        reader = csv.DictReader(manifest_stream)
        prepared = StringIO()
        writer = csv.DictWriter(prepared, fieldnames=reader.fieldnames)
        writer.writeheader()
        for row in reader:
            if row.get("type") == "scope":
                continue
            # A blank separator row must stay blank. spinta reads it as an append to the open resource,
            # and any value there is an update, which spinta rejects.
            if not row.get("visibility") and any(row.values()):
                row["visibility"] = "public"
            writer.writerow(row)
        prepared.seek(0)
        return prepared

    def _get_main_dataset_name(self, manifest_stream: StringIO, dataset: Dataset) -> str | None:
        """
        Identify the main dataset name from the exported manifest.
        """
        manifest_stream.seek(0)
        state = read_structure(csv.DictReader(manifest_stream))
        datasets = _get_manifest_datasets_to_process(state, dataset)
        if not datasets:
            return None
        _, meta = datasets[0]
        return meta.name


def _legacy_metadata(version: _Version, model_cls: type, element_uuid: str) -> Metadata | None:
    """The legacy `Metadata` row of an element in `version`: the form instance and the writes that stay legacy (D-008)."""
    return Metadata.objects.filter(
        metadata_version=version,
        content_type=ContentType.objects.get_for_model(model_cls),
        uuid=element_uuid,
    ).first()


def _legacy_object(version: _Version, model_cls: type, element_uuid: str):
    """The legacy object of an element in `version`, None when the draft has no legacy row (a copy, D-044)."""
    row = _legacy_metadata(version, model_cls, element_uuid)
    return row.object if row is not None else None


# The element access text of a row, on the access scale (`services._get_access`).
_ACCESS_CODES = {
    "private": structure_access.PRIVATE,
    "protected": structure_access.PROTECTED,
    "public": structure_access.PUBLIC,
    "open": structure_access.OPEN,
}


def _model_url(version: _Version, model_name: str) -> str:
    return reverse("model-structure", args=[version.dataset_id, version.pk, model_name])


def _property_url(version: _Version, model_name: str, prop_name: str) -> str:
    return reverse("property-structure", args=[version.dataset_id, version.pk, model_name, prop_name])


def _ref_prop_names(ref_props) -> str:
    """The keys of a reference as the element row holds them: the property names, comma list, in order (D-041)."""
    metas = (prop.metadata.first() for prop in ref_props or ())
    return ", ".join(meta.name for meta in metas if meta)


def _is_visible(visibility: str | None, allowed: set[int]) -> bool:
    """The element's visibility (a string) is one the user may view, or none."""
    level = visibility_level(visibility)
    return level is None or level in allowed


class EnumCreateView(PermissionRequiredMixin, CreateView):
    model = EnumItem
    form_class = EnumForm
    template_name = "base_form.html"

    dataset: Dataset
    model_obj: ModelRow
    property: PropertyRow

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        self.model_obj = model_row_named(self.metadata_version, kwargs.get("model"))
        if not self.model_obj:
            raise Http404("No Model matches the given query.")
        self.property = property_row(
            self.metadata_version, self.model_obj.uuid, self.model_obj.name, kwargs.get("prop")
        )
        if not self.property:
            raise Http404("No Property matches the given query.")
        if self.metadata_version and not self.metadata_version.is_draft():
            messages.error(request, _("Negalima kurti naujos reikšmės, kai versijos būsena nėra juodraštis."))
            return redirect(self.property.get_absolute_url())

        if self.property.type not in TYPE_CHECKER_MAP:
            error_msg = _('Reikšmių duomenų lauko tipui "{metadata_type}" kurti negalima').format(
                metadata_type=self.property.type
            )
            messages.error(request, error_msg)
            return redirect(self.property.get_absolute_url())

        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["version"] = self.metadata_version
        kwargs["prop_uuid"] = self.property.uuid
        kwargs["user"] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )

        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Galimos reikšmės pridėjimas")
        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("dataset-list"): _("Duomenų ištekliai"),
            reverse("dataset-detail", args=[self.dataset.pk]): self.dataset.title,
            reverse("dataset-structure", args=[self.dataset.pk, self.metadata_version.pk]): structure_title,
        }
        if self.model_obj.name:
            url = reverse("model-structure", args=[self.dataset.pk, self.metadata_version.pk, self.model_obj.name])
            context["parent_links"][url] = self.model_obj.title or self.model_obj.name
        if self.model_obj.name and self.property.name:
            url = reverse(
                "property-structure",
                args=[self.dataset.pk, self.metadata_version.pk, self.model_obj.name, self.property.name],
            )
            context["parent_links"][url] = self.property.title or self.property.name
        return context

    def form_valid(self, form):
        ensure_dataset_header(self.metadata_version)
        legacy_prop = _legacy_object(self.metadata_version, Property, self.property.uuid)
        value = form.cleaned_data.get("value")
        visibility = form.cleaned_data.get("visibility")
        status = form.cleaned_data.get("status") or Status.objects.filter(is_default=True).first()
        eli = form.cleaned_data.get("eli")
        # The legacy row and the item row share the uuid, so the item routes find the legacy row (D-008).
        item_uuid = str(uuid.uuid4())

        add_inline_enum_item(
            self.metadata_version,
            self.property.uuid,
            item_uuid,
            prepare=value,
            source=form.cleaned_data.get("source"),
            access=form.cleaned_data.get("access") or None,
            visibility=visibility,
            status=status,
            eli=eli,
            title=form.cleaned_data.get("title"),
            description=form.cleaned_data.get("description"),
        )
        if legacy_prop is None:  # a copy has no legacy rows (D-044)
            return redirect(self.property.get_absolute_url())

        self.object: EnumItem = form.save(commit=False)
        self.object.metadata_version_id = self.metadata_version.pk
        if enum := legacy_prop.enums.first():
            self.object.enum = enum
        else:
            self.object.enum = Enum.objects.create(
                content_type=ContentType.objects.get_for_model(Property),
                object_id=legacy_prop.pk,
                name="",
                metadata_version_id=self.metadata_version.pk,
            )
        self.object.save()
        Metadata.objects.create(
            uuid=item_uuid,
            dataset=self.dataset,
            content_type=ContentType.objects.get_for_model(EnumItem),
            object_id=self.object.pk,
            name=self.object.enum.name,
            type="enum",
            prepare=value,
            visibility=visibility,
            status=status,
            eli=eli,
            prepare_ast=spinta_adapter.parse_expression(value),
            source=form.cleaned_data.get("source"),
            access=form.cleaned_data.get("access") or None,
            title=form.cleaned_data.get("title"),
            description=form.cleaned_data.get("description"),
            version=1,
            metadata_version=self.metadata_version,
        )

        # Save history
        legacy_prop.save()

        return redirect(self.property.get_absolute_url())


class EnumUpdateView(PermissionRequiredMixin, UpdateView):
    model = EnumItem
    form_class = EnumForm
    template_name = "base_form.html"

    dataset: Dataset
    metadata_version: _Version
    model_obj: ModelRow
    property: PropertyRow
    item: EnumItemElement

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        allowed_visibility_model = get_allowed_visibilities(self.request.user, self.dataset, Action.VIEW)
        allowed_visibility_property = get_allowed_visibilities(
            self.request.user, self.dataset, Action.VIEW, model_class=Property
        )
        self.model_obj = model_row_named(self.metadata_version, kwargs.get("model"))
        if self.model_obj is None or not _is_visible(self.model_obj.element.visibility, allowed_visibility_model):
            raise Http404("No Model matches the given query.")
        self.property = property_row(
            self.metadata_version, self.model_obj.uuid, self.model_obj.name, kwargs.get("prop")
        )
        if self.property is None or not _is_visible(self.property.element.visibility, allowed_visibility_property):
            raise Http404("No Property matches the given query.")
        if self.metadata_version and not self.metadata_version.is_draft():
            messages.error(request, _("Negalima redaguoti reikšmės, kai versijos būsena nėra juodraštis."))
            return redirect(self.property.get_absolute_url())

        if self.property.type not in TYPE_CHECKER_MAP:
            error_msg = _('Reikšmių duomenų lauko tipui "{metadata_type}" keisti negalima').format(
                metadata_type=self.property.type
            )
            messages.error(request, error_msg)
            return redirect(self.property.get_absolute_url())

        self.item = enum_item_element(self.metadata_version, enum_uuid(self.property.uuid, ""), kwargs.get("enum_item"))
        if self.item is None:
            raise Http404("No Enum item matches the given query.")
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None):
        metadata = _legacy_metadata(self.metadata_version, EnumItem, self.item.uuid)
        return metadata.object if metadata else None  # None on a copy: no legacy row (D-044)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset) and _is_visible(
            self.item.visibility,
            get_allowed_visibilities(self.request.user, self.dataset, Action.VIEW, model_class=Enum),
        )

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["version"] = self.metadata_version
        kwargs["prop_uuid"] = self.property.uuid
        kwargs["item_uuid"] = self.item.uuid
        kwargs["user"] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Galimos reikšmės redagavimas")
        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("dataset-list"): _("Duomenų ištekliai"),
            reverse("dataset-detail", args=[self.dataset.pk]): self.dataset.title,
            reverse("dataset-structure", args=[self.dataset.pk, self.metadata_version.pk]): structure_title,
        }
        if self.model_obj.name:
            url = reverse("model-structure", args=[self.dataset.pk, self.metadata_version.pk, self.model_obj.name])
            context["parent_links"][url] = self.model_obj.title or self.model_obj.name
        if self.model_obj.name and self.property.name:
            url = reverse(
                "property-structure",
                args=[self.dataset.pk, self.metadata_version.pk, self.model_obj.name, self.property.name],
            )
            context["parent_links"][url] = self.property.title or self.property.name
        return context

    @transaction.atomic
    def form_valid(self, form):
        legacy_prop = _legacy_object(self.metadata_version, Property, self.property.uuid)
        value = form.cleaned_data.get("value")
        status = form.cleaned_data.get("status")

        if self.object is not None:
            self.object: EnumItem = form.save()
            old_metadata = self.object.metadata.first()
            if metadata := self.object.metadata.first():
                metadata.prepare = value
                metadata.prepare_ast = spinta_adapter.parse_expression(value)
                metadata.source = form.cleaned_data.get("source")
                metadata.access = form.cleaned_data.get("access") or None
                metadata.title = form.cleaned_data.get("title")
                metadata.description = form.cleaned_data.get("description")
                metadata.visibility = form.cleaned_data.get("visibility")
                metadata.eli = form.cleaned_data.get("eli")
                metadata.status = form.cleaned_data.get("status")
                metadata.version += 1
                metadata.status = form.cleaned_data.get("status") or form.initial.get("status")

                if latest_version := metadata.metadataversion_set.order_by("-version__created").first():
                    latest_version_fields_changed = none_to_string(latest_version.prepare) != none_to_string(
                        metadata.prepare
                    ) or none_to_string(latest_version.source) != none_to_string(metadata.source)

                    latest_version_status_changed = latest_version.status != metadata.status

                    if latest_version_fields_changed or latest_version_status_changed:
                        metadata.draft = True
                    else:
                        metadata.draft = False

                if self.should_reset_to_default_status(old_metadata, metadata):
                    metadata.status = Status.objects.filter(is_default=True).first()
                metadata.save()
                status = metadata.status
        else:  # a copy: the element row is the old row, and the reset rule reads it (D-044)
            status = form.cleaned_data.get("status") or form.initial.get("status")
            old = SimpleNamespace(
                prepare=self.item.prepare,
                source=self.item.source,
                status=Status.objects.filter(codename=self.item.status).first(),
            )
            new = SimpleNamespace(prepare=value, source=form.cleaned_data.get("source"), status=status)
            if self.should_reset_to_default_status(old, new):
                status = Status.objects.filter(is_default=True).first()
        # The element row is written with or without the legacy row, so the same values reach it (spec 6.3).
        edit_element(
            self.metadata_version,
            self.item.uuid,
            inline_item_values(
                prepare=value,
                source=form.cleaned_data.get("source"),
                access=form.cleaned_data.get("access") or None,
                visibility=form.cleaned_data.get("visibility"),
                status=status,
                eli=form.cleaned_data.get("eli"),
                title=form.cleaned_data.get("title"),
                description=form.cleaned_data.get("description"),
            ),
        )
        # Save history
        if legacy_prop is not None:
            legacy_prop.save()

        return redirect(self.property.get_absolute_url())

    @staticmethod
    def should_reset_to_default_status(old_object, new_object):
        """Reset status to default if metadata changed but status wasn't explicitly updated."""
        metadata_changed = (
            old_object
            and none_to_string(old_object.prepare) != none_to_string(new_object.prepare)
            or none_to_string(old_object.source) != none_to_string(new_object.source)
        )
        status_unchanged = old_object.status == new_object.status or new_object.status is None

        return metadata_changed and status_unchanged


class EnumDeleteView(PermissionRequiredMixin, DeleteView):
    model = EnumItem
    template_name = "confirm_delete.html"

    dataset: Dataset
    metadata_version: _Version
    model_obj: ModelRow
    property: PropertyRow
    item: EnumItemElement

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        self.model_obj = model_row_named(self.metadata_version, kwargs.get("model"))
        if self.model_obj is None:
            raise Http404("No Model matches the given query.")
        self.property = property_row(
            self.metadata_version, self.model_obj.uuid, self.model_obj.name, kwargs.get("prop")
        )
        if self.property is None:
            raise Http404("No Property matches the given query.")
        if self.metadata_version and not self.metadata_version.is_draft():
            messages.error(request, _("Negalima trinti reikšmės, kai versijos būsena nėra juodraštis."))
            return redirect(self.property.get_absolute_url())
        self.item = enum_item_element(self.metadata_version, enum_uuid(self.property.uuid, ""), kwargs.get("enum_item"))
        if self.item is None:
            raise Http404("No Enum item matches the given query.")
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None):
        metadata = _legacy_metadata(self.metadata_version, EnumItem, self.item.uuid)
        return metadata.object if metadata else None  # None on a copy: no legacy row (D-044)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset) and _is_visible(
            self.item.visibility,
            get_allowed_visibilities(self.request.user, self.dataset, Action.VIEW, model_class=Enum),
        )

    def get_success_url(self):
        return self.property.get_absolute_url()

    def get_context_data(self, **kwargs):
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )

        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Galimos reikšmės šalinimas")
        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("dataset-list"): _("Duomenų ištekliai"),
            reverse("dataset-detail", args=[self.dataset.pk]): self.dataset.title,
            reverse("dataset-structure", args=[self.dataset.pk, self.metadata_version.pk]): structure_title,
        }
        if self.model_obj.name:
            url = reverse("model-structure", args=[self.dataset.pk, self.metadata_version.pk, self.model_obj.name])
            context["parent_links"][url] = self.model_obj.title or self.model_obj.name
        if self.model_obj.name and self.property.name:
            url = reverse(
                "property-structure",
                args=[self.dataset.pk, self.metadata_version.pk, self.model_obj.name, self.property.name],
            )
            context["parent_links"][url] = self.property.title or self.property.name
        return context

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        success_url = self.get_success_url()
        legacy_prop = _legacy_object(self.metadata_version, Property, self.property.uuid)
        if self.object is not None:
            self.object.delete()
        delete_element(self.metadata_version, self.item.uuid)

        # Save history
        if legacy_prop is not None:
            legacy_prop.save()

        return redirect(success_url)


def _rename_named_enum(version: _Version, enum: EnumElement, name: str) -> None:
    """Renames a named list: the list moves to the uuid of its new name, and its items to its parent link (spec 6.9, D-011).

    The old list and its items are not current after it. A list the draft had under the new name (renamed away earlier) is
    restored, as the writers restore a deleted element.
    """
    new_uuid = enum_uuid(enum.owner_uuid, name)
    old_row = VersionElement.objects.get(version=version, uuid=enum.uuid)
    values = {"name": name, "owner_uuid": enum.owner_uuid}
    with transaction.atomic():
        if VersionElement.objects.filter(version=version, uuid=new_uuid).exists():
            edit_element(version, new_uuid, values, index=old_row.index or 0)
        else:
            add_element(version, EnumElement, values, index=old_row.index, element_uuid=new_uuid)
        for item in list(enum_items(version, enum.uuid)):
            edit_element(version, item.uuid, {"enum_uuid": new_uuid})
        delete_element(version, enum.uuid)


def _delete_named_enum(version: _Version, enum: EnumElement) -> None:
    """Deletes a named list and its items from the draft (spec 6.9, D-011)."""
    with transaction.atomic():
        for item in list(enum_items(version, enum.uuid)):
            delete_element(version, item.uuid)
        delete_element(version, enum.uuid)


class _EnumNamedMixin(PermissionRequiredMixin):
    """A named enum list of the version, by its name (spec 6.9). Changes need a draft, as the item views need."""

    dataset: Dataset
    metadata_version: _Version
    enum: EnumElement

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        self.enum = enum_element(self.metadata_version, kwargs.get("enum"))
        if self.enum is None:
            raise Http404("No Enum matches the given query.")
        if not self.metadata_version.is_draft():
            messages.error(request, _("Negalima keisti reikšmių sąrašo, kai versijos būsena nėra juodraštis."))
            return redirect(self._structure_url())
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def _structure_url(self) -> str:
        return reverse("dataset-structure", args=[self.dataset.pk, self.metadata_version.pk])

    def get_context_data(self, **kwargs):
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        context = super().get_context_data(**kwargs)
        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("dataset-list"): _("Duomenų ištekliai"),
            reverse("dataset-detail", args=[self.dataset.pk]): self.dataset.title,
            self._structure_url(): structure_title,
        }
        return context


class EnumNamedUpdateView(_EnumNamedMixin, FormView):
    form_class = EnumNameForm
    template_name = "base_form.html"

    def get_initial(self):
        return {"name": self.enum.name}

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["version"] = self.metadata_version
        kwargs["current"] = self.enum.name
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Reikšmių sąrašo redagavimas")
        return context

    def form_valid(self, form):
        if (name := form.cleaned_data["name"]) != self.enum.name:
            _rename_named_enum(self.metadata_version, self.enum, name)
        return redirect(self._structure_url())


class EnumNamedDeleteView(_EnumNamedMixin, TemplateView):
    template_name = "confirm_delete.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Reikšmių sąrašo šalinimas")
        context["object"] = self.enum.name
        return context

    def post(self, request, *args, **kwargs):
        _delete_named_enum(self.metadata_version, self.enum)
        return redirect(self._structure_url())


class ModelCreateView(PermissionRequiredMixin, CreateView):
    model = Metadata
    template_name = "base_form.html"
    form_class = ModelCreateForm

    dataset: Dataset
    models: List[ModelRow]

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        version_id = kwargs.get("version_id")
        if version_id is not None:
            self.metadata_version = get_object_or_404(
                _Version,
                pk=version_id,
                dataset=self.dataset,
            )
        else:
            self.metadata_version = None

        if self.metadata_version and not self.metadata_version.is_draft():
            messages.error(request, _("Negalima kurti naujo modelio, kai versijos būsena nėra juodraštis."))
            return redirect(self.dataset.get_absolute_url())

        allowed_visibility_model = get_allowed_visibilities(self.request.user, self.dataset, Action.STRUCTURE)
        if self.metadata_version is None:
            self.models = []
        else:
            self.models = shown_model_rows(
                self.metadata_version,
                allowed_visibility_model,
                public_only=not has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset),
            )
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def form_valid(self, form):
        self.object: Metadata = form.save(commit=False)
        if not self.metadata_version:
            self.metadata_version = create_draft(self.dataset)
        ensure_dataset_header(self.metadata_version)
        distribution = form.cleaned_data.get("distribution")

        self.object.uuid = str(uuid.uuid4())
        model = Model.objects.create(
            dataset=self.dataset,
            is_parameterized=form.cleaned_data.get("is_parameterized", False),
            metadata_version=self.metadata_version,
            distribution=distribution,
            element_uuid=self.object.uuid,
        )
        self.object.metadata_version = self.metadata_version
        self.object.object = model
        self.object.dataset = self.dataset
        self.object.version = 1
        self.object.name = get_model_name(self.dataset, self.object.name)
        self.object.level_given = form.cleaned_data.get("level")
        if not self.object.status:
            self.object.status = Status.objects.filter(is_default=True).first()
        if form.cleaned_data.get("uri"):
            self.object.level = 5
        else:
            self.object.level = self.object.level_given
        if self.object.prepare:
            self.object.prepare_ast = spinta_adapter.parse_expression(self.object.prepare)
        else:
            self.object.prepare_ast = ""
        self.object.save()
        add_element(
            self.metadata_version,
            ModelElement,
            model_element_values(
                self.object,
                ref="",
                is_parameterized=form.cleaned_data.get("is_parameterized", False),
                distribution_uuid=distribution.element_uuid if distribution else "",
            ),
            element_uuid=self.object.uuid,
        )

        if base_model := form.cleaned_data.get("base"):
            base = Base.objects.create(model=base_model, metadata_version=self.metadata_version)
            model.base = base
            model.save()

            if base_model.metadata.first() and base_model.metadata.first().uri:
                base_level = 5
            else:
                base_level = form.cleaned_data.get("base_level")
            base_ref = form.cleaned_data.get("base_ref")
            base_ref_names = ", ".join(base_ref.values_list("metadata__name", flat=True)) if base_ref else ""
            base_uuid = str(uuid.uuid4())

            Metadata.objects.create(
                uuid=base_uuid,
                dataset=self.dataset,
                content_type=ContentType.objects.get_for_model(Base),
                object_id=base.pk,
                name=str(base_model),
                version=1,
                level=base_level,
                level_given=form.cleaned_data.get("base_level"),
                prepare_ast="",
                ref=base_ref_names,
                metadata_version=self.metadata_version,
            )
            write_model_base(
                self.metadata_version,
                self.object.uuid,
                base_uuid,
                base_element_values(
                    name=str(base_model),
                    ref=base_ref_names,
                    level_given=form.cleaned_data.get("base_level"),
                ),
            )

            if base_ref:
                for i, ref_prop in enumerate(base_ref, start=1):
                    PropertyList.objects.create(
                        content_type=ContentType.objects.get_for_model(Base),
                        object_id=base.pk,
                        property=ref_prop,
                        order=i,
                        metadata_version=self.metadata_version,
                    )

        model.update_level()
        self.dataset.update_level()

        return redirect(_model_url(self.metadata_version, self.object.name.split("/")[-1]))

    def get_context_data(self, **kwargs):
        structure_title = (
            self.metadata_version.external_version
            if self.metadata_version and self.metadata_version.external_version
            else _("Juodraštis")
        )
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Modelio pridėjimas")
        if self.metadata_version:
            structure_url = reverse("dataset-structure", args=[self.dataset.pk, self.metadata_version.pk])
        else:
            structure_url = reverse("dataset-structure-no-version", args=[self.dataset.pk])

        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("dataset-list"): _("Duomenų ištekliai"),
            reverse("dataset-detail", args=[self.dataset.pk]): self.dataset.title,
            structure_url: structure_title,
        }

        return context

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["dataset"] = self.dataset
        kwargs["metadata_version"] = self.metadata_version
        kwargs["user"] = self.request.user
        return kwargs


class ModelDeleteView(LoginRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk, version_id, model):
        dataset = get_object_or_404(Dataset, pk=pk)
        metadata_version = get_object_or_404(_Version, pk=version_id, dataset=dataset)
        if not has_perm(request.user, Action.STRUCTURE, Dataset, dataset):
            return JsonResponse({"error": "Permission denied"}, status=403)
        if metadata_version and not metadata_version.is_draft():
            return JsonResponse({"error": "Permission denied"}, status=403)
        model_row = model_row_named(metadata_version, model)
        if model_row is None:
            raise Http404("No Model matches the given query.")
        if (legacy := _legacy_object(metadata_version, Model, model_row.uuid)) is not None:
            legacy.delete()
        delete_element(metadata_version, model_row.uuid)
        return JsonResponse({"success": True})


class ModelUpdateView(DatasetBreadcrumbsMixin, PermissionRequiredMixin, UpdateView):
    model = Metadata
    template_name = "base_form.html"
    form_class = ModelUpdateForm

    dataset: Dataset
    model_obj: ModelRow

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        if self.metadata_version and not self.metadata_version.is_draft():
            messages.error(request, _("Negalima redaguoti modelio, kai versijos būsena nėra juodraštis."))
            return redirect(self.dataset.get_absolute_url())
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None):
        allowed_vis = get_allowed_visibilities(self.request.user, self.dataset, Action.STRUCTURE)
        self.model_obj = model_row_named(self.metadata_version, self.kwargs.get("model"))
        if self.model_obj is None or not _is_visible(self.model_obj.element.visibility, allowed_vis):
            raise Http404("No Model matches the given query.")
        return _legacy_metadata(self.metadata_version, Model, self.model_obj.uuid)  # None on a copy (D-044)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    @transaction.atomic
    def form_valid(self, form):
        old_object = self.get_object()
        model = old_object.object if old_object is not None else None
        self.object: Metadata = form.save(commit=False)
        distribution = form.cleaned_data.get("distribution")
        is_parameterized = form.cleaned_data.get("is_parameterized", False)
        if model is not None:
            old_model_distribution = model.distribution
            model.is_parameterized = is_parameterized
            model.distribution = distribution
            model.save()

            if old_model_distribution and old_model_distribution != model.distribution:
                old_model_distribution.delete_resource_metadata_if_has_no_models()

        model_ref = form.cleaned_data.get("ref")
        self.object.status = form.cleaned_data.get("status") or form.initial.get("status")
        if old_object is not None:
            self.object.version += 1
        self.object.name = get_model_name(self.dataset, self.object.name)
        self.object.level_given = form.cleaned_data.get("level")
        if form.cleaned_data.get("uri"):
            self.object.level = 5
        else:
            self.object.level = self.object.level_given
        if self.object.prepare:
            self.object.prepare_ast = spinta_adapter.parse_expression(self.object.prepare)
        else:
            self.object.prepare_ast = ""
        self.object.ref = ", ".join(model_ref.values_list("metadata__name", flat=True)) if model_ref else ""
        if old_object is not None:
            self.object.save()

        if model is not None:
            model.property_list.all().delete()
            if model_ref:
                for i, ref_prop in enumerate(model_ref, start=1):
                    PropertyList.objects.create(
                        content_type=ContentType.objects.get_for_model(Model),
                        object_id=model.pk,
                        property=ref_prop,
                        order=i,
                        metadata_version=self.metadata_version,
                    )

        base_meta = None
        if base_model := form.cleaned_data.get("base"):
            if base_model.metadata.first() and base_model.metadata.first().uri:
                base_level = 5
            else:
                base_level = form.cleaned_data.get("base_level")
            base_ref = form.cleaned_data.get("base_ref")
            base_ref_names = ", ".join(base_ref.values_list("metadata__name", flat=True)) if base_ref else ""
            if model is not None:
                if model.base and model.base.model == base_model:
                    base = model.base
                else:
                    if model.base:
                        model.base.delete()

                    base = Base.objects.create(model=base_model, metadata_version=self.metadata_version)
                    model.base = base
                    model.save()

                    Metadata.objects.create(
                        uuid=str(uuid.uuid4()),
                        dataset=self.dataset,
                        content_type=ContentType.objects.get_for_model(Base),
                        object_id=base.pk,
                        name=str(base_model),
                        version=1,
                        level=base_level,
                        level_given=form.cleaned_data.get("base_level"),
                        prepare_ast="",
                        metadata_version=self.metadata_version,
                    )

                base_meta = base.metadata.first()
                if base_meta:
                    base_meta.level = base_level
                    base_meta.level_given = form.cleaned_data.get("base_level")
                    base_meta.version += 1
                    base_meta.ref = base_ref_names
                    base_meta.save()

                base.property_list.all().delete()
                if base_ref:
                    for i, ref_prop in enumerate(base_ref, start=1):
                        PropertyList.objects.create(
                            content_type=ContentType.objects.get_for_model(Base),
                            object_id=base.pk,
                            property=ref_prop,
                            order=i,
                            metadata_version=self.metadata_version,
                        )
            write_model_base(
                self.metadata_version,
                self.model_obj.uuid,
                base_meta.uuid if base_meta else None,
                base_element_values(
                    name=str(base_model),
                    ref=base_ref_names,
                    level_given=form.cleaned_data.get("base_level"),
                ),
            )
        else:
            if model is not None and model.base:
                model.base.delete()
            write_model_base(self.metadata_version, self.model_obj.uuid, None, None)

        # if name was changed, need to change related object metadata where updated model is base or ref model
        if "name" in form.changed_data:
            rename_references(self.metadata_version, self.model_obj.element.name, self.object.name)
        if model is not None and "name" in form.changed_data:
            if ref_model_base := model.ref_model_base.all():
                for item in ref_model_base:
                    if metadata := item.metadata.first():
                        metadata.name = self.object.name
                        metadata.save()

            if ref_model_properties := model.ref_model_properties.all():
                for item in ref_model_properties:
                    if metadata := item.metadata.first():
                        metadata.ref = self.object.name
                        metadata.save()

        if model is not None:
            model.update_level()
        self.dataset.update_level()

        if old_object is not None and (
            latest_version := self.object.metadataversion_set.order_by("-version__created").first()
        ):
            latest_version_fields_changed = (
                latest_version.name != self.object.name
                or latest_version.base != object_to_none(model.base)
                or none_to_string(latest_version.ref) != none_to_string(self.object.ref)
                or latest_version.level_given != self.object.level_given
            )

            latest_version_status_changed = latest_version.status != self.object.status

            if latest_version_fields_changed or latest_version_status_changed:
                self.object.draft = True
            else:
                self.object.draft = False

        if old_object is not None:
            old = old_object
        else:  # a copy: the element row is the old row, and the reset rule reads it (D-044)
            element = self.model_obj.element
            base_row = base_element(self.metadata_version, self.model_obj.uuid)
            old = SimpleNamespace(
                name=element.name,
                ref=element.ref,
                level_given=element.level_given,
                status=Status.objects.filter(codename=element.status).first(),
                object=SimpleNamespace(base=base_row),
            )
        if self.should_reset_to_default_status(old, self.object, form):
            self.object.status = Status.objects.filter(is_default=True).first()
        if old_object is not None:
            self.object.save()
        edit_element(
            self.metadata_version,
            self.model_obj.uuid,
            model_element_values(
                self.object,
                ref=self.object.ref,
                is_parameterized=is_parameterized,
                distribution_uuid=distribution.element_uuid if distribution else "",
            ),
        )

        return redirect(_model_url(self.metadata_version, self.object.name.split("/")[-1]))

    def get_breadcrumbs(self) -> List[Crumb]:
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        crumbs = self.dataset_hierarchy(self.dataset, include_home=True)
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse("dataset-structure", args=[self.dataset.pk, self.metadata_version.pk]),
            )
        )
        crumbs.append(
            Crumb(
                title=self.model_obj.title or self.model_obj.name,
                url=reverse("model-structure", args=[self.dataset.pk, self.metadata_version.pk, self.model_obj.name]),
            )
        )
        crumbs.append(Crumb(title=_("Modelio redagavimas"), url=None, is_current=True))
        return crumbs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Modelio redagavimas")
        context["page_title"] = build_page_title_context(
            dataset=self.dataset,
            model=self.model_obj,
            language_code=self.request.LANGUAGE_CODE,
        )
        return context

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["dataset"] = self.dataset
        kwargs["metadata_version"] = self.metadata_version
        kwargs["user"] = self.request.user
        kwargs["model_uuid"] = self.model_obj.uuid
        return kwargs

    @staticmethod
    def should_reset_to_default_status(old_object, new_object, form):
        """Reset status to default if metadata changed but status wasn't explicitly updated."""
        metadata_changed = (
            old_object.name != new_object.name
            or old_object.object.base != form.cleaned_data.get("base")
            or none_to_string(old_object.ref) != none_to_string(new_object.ref)
            or old_object.level_given != new_object.level_given
        )

        status_unchanged = old_object.status == new_object.status or new_object.status is None

        return metadata_changed and status_unchanged


class PropertyCreateView(DatasetBreadcrumbsMixin, PermissionRequiredMixin, CreateView):
    model = Metadata
    template_name = "vitrina/structure/property_form.html"
    form_class = PropertyForm

    dataset: Dataset
    model_obj: ModelRow

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        allowed_visibility_model = get_allowed_visibilities(self.request.user, self.dataset, Action.STRUCTURE)
        self.model_obj = model_row_named(self.metadata_version, self.kwargs.get("model"))
        if self.model_obj is None or not _is_visible(self.model_obj.element.visibility, allowed_visibility_model):
            raise Http404("No Model matches the given query.")
        if self.metadata_version and not self.metadata_version.is_draft():
            messages.error(request, _("Negalima kurti naujo duomenų lauko, kai versijos būsena nėra juodraštis."))
            return redirect(self.model_obj.get_absolute_url())
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def form_valid(self, form):
        ensure_dataset_header(self.metadata_version)
        legacy_model = _legacy_object(self.metadata_version, Model, self.model_obj.uuid)
        self.object: Metadata = form.save(commit=False)
        self.object.metadata_version = self.metadata_version
        self.object.uuid = str(uuid.uuid4())
        self.object.dataset = self.dataset
        self.object.version = 1
        self.object.level_given = self.object.level
        if self.object.prepare:
            self.object.prepare_ast = spinta_adapter.parse_expression(self.object.prepare)
        else:
            self.object.prepare_ast = ""
        # A copy has no legacy model, so the property gets no legacy row (D-044).
        prop = None
        if legacy_model is not None:
            prop = Property.objects.create(
                model=legacy_model, metadata_version=self.metadata_version, element_uuid=self.object.uuid
            )
            self.object.object = prop
        ref_props_text = ""
        if self.object.type == "ref":
            ref = form.cleaned_data.get("ref")
            ref_props = form.cleaned_data.get("ref_props")
            if ref and ref.metadata.first():
                self.object.ref = ref.metadata.first().name
                if prop is not None:
                    prop.ref_model = ref
                    prop.save()
                    if ref_props:
                        for i, ref_prop in enumerate(ref_props, start=1):
                            PropertyList.objects.create(
                                content_type=ContentType.objects.get_for_model(Property),
                                object_id=prop.pk,
                                property=ref_prop,
                                order=i,
                                metadata_version=self.metadata_version,
                            )
                ref_props_text = _ref_prop_names(ref_props)
        else:
            self.object.ref = form.cleaned_data.get("ref_others")
        if not self.object.status:
            self.object.status = Status.objects.filter(is_default=True).first()
        if prop is not None:
            self.object.save()
        add_element(
            self.metadata_version,
            PropertyElement,
            property_element_values(self.object, model_uuid=self.model_obj.uuid, ref_props=ref_props_text),
            element_uuid=self.object.uuid,
        )

        if legacy_model is not None:
            legacy_model.update_level()
        self.dataset.update_level()

        return redirect(_property_url(self.metadata_version, self.model_obj.name, self.object.name))

    def get_breadcrumbs(self) -> List[Crumb]:
        crumbs = self.dataset_hierarchy(dataset=self.dataset)
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse("dataset-structure", args=[self.dataset.pk, self.metadata_version.pk]),
            )
        )
        crumbs.append(
            Crumb(
                title=self.model_obj.title or self.model_obj.name,
                url=reverse("model-structure", args=[self.dataset.pk, self.metadata_version.pk, self.model_obj.name]),
            )
        )
        crumbs.append(Crumb(title=_("Duomenų lauko pridėjimas"), url=None, is_current=True))
        return crumbs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Duomenų lauko pridėjimas")
        return context

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["metadata_version"] = self.metadata_version
        kwargs["model_uuid"] = self.model_obj.uuid
        kwargs["user"] = self.request.user
        return kwargs


class PropertyUpdateView(DatasetBreadcrumbsMixin, PermissionRequiredMixin, UpdateView):
    model = Metadata
    template_name = "vitrina/structure/property_form.html"
    form_class = PropertyForm

    dataset: Dataset
    model_obj: ModelRow
    prop_row: PropertyRow

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        allowed_visibility_model = get_allowed_visibilities(self.request.user, self.dataset, Action.VIEW)
        allowed_visibility_property = get_allowed_visibilities(
            self.request.user, self.dataset, Action.VIEW, model_class=Property
        )
        self.model_obj = model_row_named(self.metadata_version, kwargs.get("model"))
        if self.model_obj is None or not _is_visible(self.model_obj.element.visibility, allowed_visibility_model):
            raise Http404("No Model matches the given query.")
        if self.metadata_version and not self.metadata_version.is_draft():
            messages.error(request, _("Negalima redaguoti naujo duomenų lauko, kai versijos būsena nėra juodraštis."))
            return redirect(self.model_obj.get_absolute_url())
        self.prop_row = property_row(
            self.metadata_version, self.model_obj.uuid, self.model_obj.name, kwargs.get("prop")
        )
        if self.prop_row is None or not _is_visible(self.prop_row.element.visibility, allowed_visibility_property):
            raise Http404("No Property matches the given query.")
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None):
        return _legacy_metadata(self.metadata_version, Property, self.prop_row.uuid)  # None on a copy (D-044)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def form_valid(self, form):
        old_object = self.get_object()
        self.object: Metadata = form.save(commit=False)
        prop = old_object.object if old_object is not None else None
        if old_object is not None:
            self.object.version += 1
        self.object.level_given = self.object.level
        self.object.status = form.cleaned_data.get("status") or form.initial.get("status")
        if self.object.prepare:
            self.object.prepare_ast = spinta_adapter.parse_expression(self.object.prepare)
        else:
            self.object.prepare_ast = ""
        ref_props_text = ""
        if self.object.type == "ref":
            ref = form.cleaned_data.get("ref")
            ref_props = form.cleaned_data.get("ref_props")
            if ref and ref.metadata.first():
                self.object.ref = ref.metadata.first().name
                if prop is not None:
                    prop.ref_model = ref
                    prop.property_list.all().delete()
                    if ref_props:
                        for i, ref_prop in enumerate(ref_props, start=1):
                            PropertyList.objects.create(
                                content_type=ContentType.objects.get_for_model(Property),
                                object_id=prop.pk,
                                property=ref_prop,
                                order=i,
                                metadata_version=self.metadata_version,
                            )
                ref_props_text = _ref_prop_names(ref_props)
        else:
            self.object.ref = form.cleaned_data.get("ref_others")
            if prop is not None:
                if prop.ref_model:
                    prop.ref_model = None
                prop.property_list.all().delete()

        if old_object is not None and (
            latest_version := self.object.metadataversion_set.order_by("-version__created").first()
        ):
            latest_version_fields_changed = (
                latest_version.name != self.object.name
                or latest_version.type_repr != self.object.type_repr
                or none_to_string(latest_version.ref) != none_to_string(self.object.ref)
                or latest_version.level_given != self.object.level_given
                or latest_version.access != self.object.access
            )
            latest_version_status_unchanged = latest_version.status != self.object.status
            if latest_version_status_unchanged or latest_version_fields_changed:
                self.object.draft = True
            else:
                self.object.draft = False

        if old_object is not None:
            old = old_object
        else:  # a copy: the element row is the old row, and the reset rule reads it (D-044)
            element = self.prop_row.element
            old = Metadata(
                name=element.name,
                type=element.type,
                type_args=element.type_args,
                required=element.required,
                unique=element.unique,
                ref=element.ref,
                level_given=element.level_given,
                access=_ACCESS_CODES.get(element.access),
                status=Status.objects.filter(codename=element.status).first(),
            )
        if self.should_reset_to_default_status(old, self.object, form):
            self.object.status = Status.objects.filter(is_default=True).first()
        if old_object is not None:
            self.object.save()
        edit_element(
            self.metadata_version,
            self.prop_row.uuid,
            property_element_values(self.object, model_uuid=self.model_obj.uuid, ref_props=ref_props_text),
        )

        if prop is not None:
            prop.model.update_level()
        self.dataset.update_level()
        if prop is not None:
            prop.save()

        return redirect(_property_url(self.metadata_version, self.model_obj.name, self.object.name))

    def get_breadcrumbs(self) -> List[Crumb]:
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        crumbs = self.dataset_hierarchy(self.dataset, include_home=True)
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse(
                    "dataset-structure", kwargs={"pk": self.dataset.pk, "version_id": self.metadata_version.pk}
                ),
            )
        )
        crumbs.append(
            Crumb(
                title=self.model_obj.title or self.model_obj.name,
                url=reverse(
                    "model-structure",
                    kwargs={
                        "pk": self.dataset.pk,
                        "version_id": self.metadata_version.pk,
                        "model": self.model_obj.name,
                    },
                ),
            )
        )
        crumbs.append(
            Crumb(
                title=self.prop_row.title or self.prop_row.name,
                url=self.prop_row.get_absolute_url(),
            )
        )
        crumbs.append(Crumb(title=_("Redaguoti"), url=None, is_current=True))
        return crumbs

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Duomenų lauko redagavimas")
        context["page_title"] = build_page_title_context(
            dataset=self.dataset,
            model=self.model_obj,
            prop=self.prop_row,
            language_code=self.request.LANGUAGE_CODE,
        )
        return context

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["metadata_version"] = self.metadata_version
        kwargs["model_uuid"] = self.model_obj.uuid
        kwargs["property_uuid"] = self.prop_row.uuid
        kwargs["user"] = self.request.user
        return kwargs

    @staticmethod
    def should_reset_to_default_status(old_object, new_object, form):
        """Reset status to default if metadata changed but status wasn't explicitly updated."""
        metadata_changed = (
            old_object.name != new_object.name
            or old_object.type_repr != new_object.type_repr
            or none_to_string(old_object.ref) != none_to_string(new_object.ref)
            or old_object.level_given != new_object.level_given
            or old_object.access != new_object.access
        )
        status_unchanged = old_object.status == new_object.status or new_object.status is None

        return metadata_changed and status_unchanged


class CreateBasePropertyView(PermissionRequiredMixin, View):
    """Inherits the property `prop` into the model, from the nearest base that has it (spec 6.9, D-008)."""

    dataset: Dataset
    metadata_version: _Version
    model_obj: ModelRow

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        allowed_visibility_model = get_allowed_visibilities(self.request.user, self.dataset, Action.STRUCTURE)
        self.model_obj = model_row_named(self.metadata_version, kwargs.get("model"))
        if self.model_obj is None or not _is_visible(self.model_obj.element.visibility, allowed_visibility_model):
            raise Http404("No Model matches the given query.")
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def get(self, request, *args, **kwargs):
        prop_name = kwargs.get("prop")
        model_url = _model_url(self.metadata_version, self.model_obj.name)
        if not self.metadata_version.is_draft():
            messages.error(request, _("Negalima pridėti bazinio duomenų lauko, kai versijos būsena nėra juodraštis."))
            return redirect(model_url)
        if prop_name not in nearest_base_properties(self.metadata_version, self.model_obj.uuid):
            raise Http404("No base property matches the given query.")
        if property_elements(self.metadata_version, self.model_obj.uuid).filter(name=prop_name).exists():
            messages.error(request, _("Modelis jau turi šį duomenų lauką."))
            return redirect(model_url)

        ensure_dataset_header(self.metadata_version)
        legacy_model = _legacy_object(self.metadata_version, Model, self.model_obj.uuid)
        element_uuid = str(uuid.uuid4())
        prop = None
        with transaction.atomic():
            if legacy_model is not None:  # a copy has no legacy model, so no legacy row (D-044)
                prop = Property.objects.create(
                    model=legacy_model, metadata_version=self.metadata_version, element_uuid=element_uuid
                )
                # The legacy row and the element row share the uuid, as the other legacy writes (D-008, D-012).
                Metadata.objects.create(
                    uuid=element_uuid,
                    dataset=self.dataset,
                    content_type=ContentType.objects.get_for_model(prop),
                    object_id=prop.pk,
                    version=1,
                    type="",
                    name=prop_name,
                    prepare_ast="",
                    metadata_version=self.metadata_version,
                )
            add_element(
                self.metadata_version,
                PropertyElement,
                {"name": prop_name, "model_uuid": self.model_obj.uuid},
                element_uuid=element_uuid,
            )
            if legacy_model is not None:
                legacy_model.update_level()

        # Save history
        if prop is not None:
            with create_revision():
                prop.save()
                set_comment(_(f'Pridėtas "{self.model_obj.name}" modelio bazinis duomenų laukas "{prop_name}".'))
                set_user(request.user)

        return redirect(model_url)


class DeleteBasePropertyView(PermissionRequiredMixin, View):
    """Removes the inherited property `prop` of the model (spec 6.9, D-008)."""

    dataset: Dataset
    metadata_version: _Version
    model_obj: ModelRow

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        allowed_visibility_model = get_allowed_visibilities(self.request.user, self.dataset, Action.STRUCTURE)
        self.model_obj = model_row_named(self.metadata_version, kwargs.get("model"))
        if self.model_obj is None or not _is_visible(self.model_obj.element.visibility, allowed_visibility_model):
            raise Http404("No Model matches the given query.")
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def get(self, request, *args, **kwargs):
        prop_name = kwargs.get("prop")
        model_url = _model_url(self.metadata_version, self.model_obj.name)
        if not self.metadata_version.is_draft():
            messages.error(request, _("Negalima šalinti bazinio duomenų lauko, kai versijos būsena nėra juodraštis."))
            return redirect(model_url)
        own = property_row(self.metadata_version, self.model_obj.uuid, self.model_obj.name, prop_name)
        if own is None or prop_name not in nearest_base_properties(self.metadata_version, self.model_obj.uuid):
            raise Http404("No inherited property matches the given query.")

        legacy_prop = _legacy_object(self.metadata_version, Property, own.uuid)  # None on a copy (D-044)
        with transaction.atomic():
            if legacy_prop is not None:
                legacy_model = legacy_prop.model
                legacy_prop.delete()
            delete_element(self.metadata_version, own.uuid)
            if legacy_prop is not None:
                legacy_model.update_level()

        # Save history
        with create_revision():
            set_comment(_(f'Pašalintas "{self.model_obj.name}" modelio bazinis duomenų laukas "{prop_name}".'))
            set_user(request.user)

        return redirect(model_url)


class _ParamMixin(PermissionRequiredMixin):
    """A param of a resource of the version, by the resource name and the param name (spec 6.9). Changes need a draft."""

    dataset: Dataset
    metadata_version: _Version
    owner_uuid: str
    param: ParamElement | None

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        owner_uuid = distribution_uuid(self.metadata_version, kwargs.get("resource"))
        if owner_uuid is None:
            raise Http404("No Resource matches the given query.")
        self.owner_uuid = owner_uuid
        self.param = None
        if "param" in kwargs:
            self.param = param_element(self.metadata_version, owner_uuid, kwargs["param"])
            if self.param is None:
                raise Http404("No Param matches the given query.")
        if not self.metadata_version.is_draft():
            messages.error(request, _("Negalima keisti parametrų, kai versijos būsena nėra juodraštis."))
            return redirect(self._resource_url())
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.UPDATE, self.dataset)

    def _resource_url(self) -> str:
        distribution = DatasetDistribution.objects.filter(
            dataset=self.dataset, metadata_version=self.metadata_version, metadata__uuid=self.owner_uuid
        ).first()
        if distribution is None:
            return reverse("dataset-structure", args=[self.dataset.pk, self.metadata_version.pk])
        return reverse(
            "resource-detail",
            kwargs={"pk": self.dataset.pk, "resource_id": distribution.pk, "version_id": self.metadata_version.pk},
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("dataset-list"): _("Duomenų ištekliai"),
            reverse("dataset-detail", args=[self.dataset.pk]): self.dataset.title,
        }
        return context


class ParamCreateView(_ParamMixin, FormView):
    form_class = ParamForm
    template_name = "base_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["metadata_version"] = self.metadata_version
        kwargs["owner_uuid"] = self.owner_uuid
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Parametro pridėjimas")
        return context

    def form_valid(self, form):
        ensure_dataset_header(self.metadata_version)
        write_param(self.metadata_version, self.owner_uuid, form.cleaned_data["name"], form.line_values())
        return redirect(self._resource_url())


class ParamUpdateView(_ParamMixin, FormView):
    form_class = ParamForm
    template_name = "base_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["metadata_version"] = self.metadata_version
        kwargs["owner_uuid"] = self.owner_uuid
        kwargs["param_uuid"] = self.param.uuid
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Parametro redagavimas")
        return context

    def form_valid(self, form):
        write_param(
            self.metadata_version,
            self.owner_uuid,
            form.cleaned_data["name"],
            form.line_values(),
            param=self.param.uuid,
        )
        return redirect(self._resource_url())


class ParamDeleteView(_ParamMixin, View):
    def post(self, request, *args, **kwargs):
        delete_param(self.metadata_version, self.param.uuid)
        return redirect(self._resource_url())


class DatasetStructureHistoryView(StructureMixin, PlanMixin, HistoryView):
    model = Dataset
    detail_url_name = "dataset-detail"
    history_url_name = "dataset-structure-history"
    plan_url_name = "dataset-plans"
    tabs_template_name = "vitrina/datasets/tabs.html"

    object: Dataset
    models: List[ModelRow]
    can_manage_structure: bool

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        version_id = kwargs.get("version_id")
        if version_id is not None:
            self.metadata_version = get_object_or_404(
                _Version,
                pk=version_id,
                dataset=self.object,
            )
        else:
            self.metadata_version = _Version.objects.filter(dataset=self.object).last()
            if self.metadata_version:
                redirect(
                    "dataset-structure-history",
                    pk=self.object.pk,
                    version_id=self.metadata_version.pk,
                )

        self.can_manage_structure = has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object)
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["selected_version"] = self.metadata_version
        context["versions"] = _Version.objects.filter(dataset=self.object).order_by("version")
        context["dataset"] = self.object
        context["can_view_members"] = has_perm(
            self.request.user,
            Action.VIEW,
            Representative,
            self.object,
        )
        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("dataset-list"): _("Duomenų ištekliai"),
            reverse("dataset-detail", args=[self.object.pk]): self.object.title,
        }
        if self.metadata_version and self.metadata_version.external_version:
            last_url = reverse("dataset-structure", args=[self.object.pk, self.metadata_version.pk])
            last_label = self.metadata_version.external_version
        elif self.metadata_version:
            last_url = reverse("dataset-structure", args=[self.object.pk, self.metadata_version.pk])
            last_label = _("Juodraštis")
        else:
            last_url = reverse("dataset-structure-no-version", args=[self.object.pk])
            last_label = _("Struktūra")

        context["parent_links"][last_url] = last_label

        return context

    def get_structure_url(self):
        if self.metadata_version:
            return reverse(
                "dataset-structure", kwargs={"pk": self.kwargs.get("pk"), "version_id": self.metadata_version.pk}
            )
        else:
            return reverse("dataset-structure-no-version", kwargs={"pk": self.kwargs.get("pk")})

    def get_data_url(self):
        if self.models and self.models[0].name and self.metadata_version:
            return reverse(
                "model-data",
                kwargs={
                    "pk": self.kwargs.get("pk"),
                    "model": self.models[0].name,
                    "version_id": self.metadata_version.pk,
                },
            )
        elif self.models and self.models[0].name and not self.metadata_version:
            return reverse(
                "model-data-no-version",
                kwargs={
                    "pk": self.kwargs.get("pk"),
                    "model": self.models[0].name,
                },
            )
        return None

    def get_api_url(self):
        return self.models[0].get_api_url() if self.models else None

    def get_history_url(self) -> str:
        if self.metadata_version:
            return reverse(
                "dataset-structure-history",
                kwargs={"pk": self.kwargs.get("pk"), "version_id": self.metadata_version.pk},
            )
        else:
            return reverse("dataset-structure-history-no-version", kwargs={"pk": self.kwargs.get("pk")})

    def get_history_objects(self):
        allowed_visibilities = get_allowed_visibilities(
            self.request.user, self.object, Action.VIEW, model_class=Property
        )
        model_uuids = [model.uuid for model in self.models]
        row_ids = [model.row.pk for model in self.models] + shown_property_row_ids(
            self.metadata_version,
            model_uuids,
            allowed_visibilities,
            public_only=not self.can_manage_structure,
        )
        return (
            Version.objects.get_for_model(VersionElement)
            .filter(object_id__in=row_ids)
            .order_by("-revision__date_created")
        )


class ModelHistoryView(StructureMixin, PlanMixin, HistoryView):
    model = Dataset
    detail_url_name = "dataset-detail"
    history_url_name = "model-history"
    plan_url_name = "dataset-plans"
    tabs_template_name = "vitrina/datasets/tabs.html"

    object: Dataset
    model_obj: ModelRow
    models: List[ModelRow]
    props: List[PropertyRow]
    can_manage_structure: bool

    def has_permission(self):
        permission = super().has_permission()
        return permission and self.model_obj.uuid in {model.uuid for model in self.models}

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.object)
        self.model_obj = model_row_named(self.metadata_version, kwargs.get("model"))
        if not self.model_obj:
            raise Http404("No Model matches the given query.")

        allowed_visibilities_structure = get_allowed_visibilities(self.request.user, self.object, Action.STRUCTURE)
        self.can_manage_structure = (
            has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object)
            and self.model_obj.visibility in allowed_visibilities_structure
        )
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        self.props = _shown_props(
            self.metadata_version, self.request.user, self.object, self.model_obj, self.can_manage_structure
        )
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_view_members"] = has_perm(
            self.request.user,
            Action.VIEW,
            Representative,
            self.object,
        )
        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("dataset-list"): _("Duomenų ištekliai"),
            reverse("dataset-detail", args=[self.object.pk]): self.object.title,
        }
        if self.metadata_version and self.metadata_version.external_version:
            last_url = reverse("dataset-structure", args=[self.object.pk, self.metadata_version.pk])
            last_label = self.metadata_version.external_version
        elif self.metadata_version:
            last_url = reverse("dataset-structure", args=[self.object.pk, self.metadata_version.pk])
            last_label = _("Juodraštis")
        else:
            last_url = reverse("dataset-structure-no-version", args=[self.object.pk])
            last_label = _("Struktūra")

        context["parent_links"][last_url] = last_label

        if self.model_obj.name:
            context["parent_links"].update(
                {
                    reverse(
                        "model-structure",
                        args=[self.kwargs.get("pk"), self.metadata_version.pk, self.model_obj.name],
                    ): self.model_obj.title or self.model_obj.name
                }
            )
        return context

    def get_structure_url(self):
        if self.model_obj.name:
            return reverse(
                "model-structure",
                kwargs={
                    "pk": self.kwargs.get("pk"),
                    "version_id": self.metadata_version.pk,
                    "model": self.model_obj.name,
                },
            )
        return None

    def get_data_url(self):
        if self.model_obj.name:
            return reverse(
                "model-data",
                kwargs={
                    "pk": self.object.pk,
                    "model": self.model_obj.name,
                    "version_id": self.metadata_version.pk,
                },
            )
        return None

    def get_api_url(self):
        return self.model_obj.get_api_url()

    def get_history_objects(self):
        row_ids = [self.model_obj.row.pk] + [prop.row.pk for prop in self.props]
        return (
            Version.objects.get_for_model(VersionElement)
            .filter(object_id__in=row_ids)
            .order_by("-revision__date_created")
        )

    def get_history_url(self) -> str | None:
        if not self.model_obj.name:
            return None
        return reverse(
            self.history_url_name,
            kwargs={
                "pk": self.kwargs.get("pk"),
                "version_id": self.metadata_version.pk,
                "model": self.model_obj.name,
            },
        )


class PropertyHistoryView(StructureMixin, PlanMixin, HistoryView):
    model = Dataset
    detail_url_name = "dataset-detail"
    history_url_name = "property-history"
    plan_url_name = "dataset-plans"
    tabs_template_name = "vitrina/datasets/tabs.html"

    object: Dataset
    model_obj: ModelRow
    property: PropertyRow
    models: List[ModelRow]
    props: List[PropertyRow]
    can_manage_structure: bool

    def has_permission(self):
        permission = super().has_permission()
        return permission and self.property.uuid in {prop.uuid for prop in self.props}

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.object)
        self.model_obj = model_row_named(self.metadata_version, kwargs.get("model"))
        if not self.model_obj:
            raise Http404("No Model matches the given query.")
        self.property = property_row(
            self.metadata_version, self.model_obj.uuid, self.model_obj.name, kwargs.get("prop")
        )
        if not self.property:
            raise Http404("No Property matches the given query.")

        allowed_visibilities_structure = get_allowed_visibilities(self.request.user, self.object, Action.STRUCTURE)
        self.can_manage_structure = (
            has_perm(self.request.user, Action.STRUCTURE, Dataset, self.object)
            and self.model_obj.visibility in allowed_visibilities_structure
        )
        self.models = _structure_models(
            self.metadata_version, self.request.user, self.object, self.can_manage_structure
        )
        self.props = _shown_props(
            self.metadata_version, self.request.user, self.object, self.model_obj, self.can_manage_structure
        )
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_view_members"] = has_perm(
            self.request.user,
            Action.VIEW,
            Representative,
            self.object,
        )
        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("dataset-list"): _("Duomenų ištekliai"),
            reverse("dataset-detail", args=[self.object.pk]): self.object.title,
        }
        if self.metadata_version and self.metadata_version.external_version:
            last_url = reverse("dataset-structure", args=[self.object.pk, self.metadata_version.pk])
            last_label = self.metadata_version.external_version
        elif self.metadata_version:
            last_url = reverse("dataset-structure", args=[self.object.pk, self.metadata_version.pk])
            last_label = _("Juodraštis")
        else:
            last_url = reverse("dataset-structure-no-version", args=[self.object.pk])
            last_label = _("Struktūra")

        context["parent_links"][last_url] = last_label

        if self.model_obj.name and self.property.name:
            context["parent_links"].update(
                {
                    reverse(
                        "model-structure",
                        args=[self.kwargs.get("pk"), self.metadata_version.pk, self.model_obj.name],
                    ): self.model_obj.title or self.model_obj.name,
                    reverse(
                        "property-structure",
                        kwargs={
                            "pk": self.kwargs.get("pk"),
                            "version_id": self.metadata_version.pk,
                            "model": self.model_obj.name,
                            "prop": self.property.name,
                        },
                    ): self.property.title or self.property.name,
                }
            )
        return context

    def get_structure_url(self):
        if self.model_obj.name and self.property.name:
            return reverse(
                "property-structure",
                kwargs={
                    "pk": self.kwargs.get("pk"),
                    "version_id": self.metadata_version.pk,
                    "model": self.model_obj.name,
                    "prop": self.property.name,
                },
            )
        return None

    def get_data_url(self):
        if self.model_obj.name:
            return reverse(
                "model-data",
                kwargs={"pk": self.object.pk, "model": self.model_obj.name, "version_id": self.metadata_version.pk},
            )
        return None

    def get_api_url(self):
        return self.model_obj.get_api_url()

    def get_history_url(self) -> str | None:
        if self.model_obj.name and self.property.name:
            return reverse(
                self.history_url_name,
                kwargs={
                    "pk": self.kwargs.get("pk"),
                    "version_id": self.metadata_version.pk,
                    "model": self.model_obj.name,
                    "prop": self.property.name,
                },
            )
        return None

    def get_history_objects(self):
        return (
            Version.objects.get_for_model(VersionElement)
            .filter(object_id=self.property.row.pk)
            .order_by("-revision__date_created")
        )


async def get_updated_summary(request, *args, **kwargs):
    model = request.GET.get("model")
    prop = request.GET.get("property")
    source_srid = request.GET.get("source_srid")
    target_srid = request.GET.get("target_srid")
    min_lng = request.GET.get("min_lng")
    min_lat = request.GET.get("min_lat")
    max_lng = request.GET.get("max_lng")
    max_lat = request.GET.get("max_lat")

    if source_srid != target_srid:
        min_lat, min_lng = transform_coordinates(min_lat, min_lng, target_srid, source_srid)
        max_lat, max_lng = transform_coordinates(max_lat, max_lng, target_srid, source_srid)

    query = f"bbox({min_lat}, {min_lng}, {max_lat}, {max_lng})"
    data = await get_data_from_spinta_async(model, f":summary/{prop}", query)
    data = data.get("_data", [])

    transformed_data = []
    for item in data:
        centroid = loads(item.get("centroid"))
        x = centroid.x
        y = centroid.y
        if source_srid != target_srid:
            x, y = transform_coordinates(centroid.x, centroid.y, source_srid, target_srid)
        item["centroid"] = [x, y]
        transformed_data.append(item)
    return JsonResponse({"data": transformed_data})


@method_decorator(flag_required("publish_button"), name="dispatch")
class PublishVersionView(PermissionRequiredMixin, CreateView):
    model = _Version
    form_class = PublishForm
    template_name = "vitrina/structure/publish_form.html"

    dataset: Dataset

    def dispatch(self, request, *args, **kwargs):
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"))
        if self.metadata_version and not self.metadata_version.is_draft():
            messages.error(request, _("Negalima publikuoti versijos, kai versijos būsena nėra juodraštis."))
            return redirect(self.dataset.get_absolute_url())

        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.STRUCTURE, self.dataset)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["dataset"] = self.dataset
        kwargs["metadata_version"] = self.metadata_version
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["dataset"] = self.dataset
        context["metadata_version"] = self.metadata_version
        return context

    def form_valid(self, form: ModelCreateForm) -> HttpResponseRedirect:
        if not self.metadata_version.is_draft():
            form.add_error(None, _("Publikuota versija negali būti publikuota dar kartą."))
            return self.form_invalid(form)
        try:
            release_draft(
                self.metadata_version,
                form.cleaned_data["number"],
                form.cleaned_data["released"],
                form.cleaned_data["description"],
            )
        except ReleaseBlocked as blocked:
            self.metadata_version.refresh_from_db()
            for problem in blocked.problems:
                form.add_error(problem.field, problem.message)
            return self.form_invalid(form)
        except IntegrityError:
            self.metadata_version.refresh_from_db()
            form.add_error("number", _("Tokia versija jau išleista."))
            return self.form_invalid(form)
        except Exception:
            logger.exception("Release of version %s failed", self.metadata_version.pk)
            self.metadata_version.refresh_from_db()
            form.add_error(None, _("Versijos išleisti nepavyko. Bandykite dar kartą."))
            return self.form_invalid(form)

        self._notify_release()
        return redirect(reverse("dataset-structure", args=[self.dataset.pk, self.metadata_version.pk]))

    def _notify_release(self) -> None:
        version = self.metadata_version
        rel_projects = Project.objects.filter(datasets=self.dataset)
        emails = []
        version_content_type = ContentType.objects.get_for_model(version)
        for proj in rel_projects:
            emails.append(proj.user.email)
            Task.objects.create(
                # FIXME: Maybe task title and describtion should be generated
                #        on display.
                title=(f"Sukurta nauja duomenų rinkinio struktūros versija: {version_content_type}, id: {version.pk}"),
                description=("Sukurta nauja duomenų rinkinio struktūros versija."),
                content_type=version_content_type,
                object_id=version.pk,
                user=proj.user,
                status=Task.CREATED,
            )

        url = f"{get_current_domain(self.request)}/datasets/{self.dataset.pk}/version/{version.pk}"
        email(
            emails,
            "new-dataset-structure-version",
            "vitrina/structure/emails/new_version.md",
            {
                "dataset": self.dataset.title,
                "url": url,
            },
        )


class VersionListView(
    PermissionRequiredMixin,
    HistoryMixin,
    DatasetStructureMixin,
    PlanMixin,
    TemplateView,
):
    template_name = "vitrina/structure/version_list.html"
    context_object_name = "dataset"
    detail_url_name = "dataset-detail"
    history_url_name = "dataset-plans-history"
    plan_url_name = "dataset-plans"

    def has_permission(self):
        dataset = get_object_or_404(Dataset, id=self.kwargs["pk"])
        return has_perm(self.request.user, Action.VIEW, dataset)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        status = self.request.GET.get("status", "not_deployed")
        context["dataset"] = self.dataset
        if status == "deployed":
            context["versions"] = (
                self.dataset.dataset_version.filter(deployed__isnull=False)
                .exclude(status=VersionStatus.DRAFT)
                .order_by("version")
            )
        else:
            context["versions"] = (
                self.dataset.dataset_version.filter(deployed__isnull=True)
                .exclude(status=VersionStatus.DRAFT)
                .order_by("version")
            )
        context["can_view_members"] = has_perm(self.request.user, Action.VIEW, Representative, self.dataset)
        context["selected_tab"] = status
        return context

    def get_history_object(self):
        return self.dataset

    def get_detail_object(self):
        return self.dataset

    def get_plan_object(self):
        return self.dataset


class VersionDetailView(
    PermissionRequiredMixin,
    HistoryMixin,
    DatasetStructureMixin,
    PlanMixin,
    TemplateView,
):
    template_name = "vitrina/structure/version_detail.html"
    context_object_name = "dataset"
    detail_url_name = "dataset-detail"
    history_url_name = "dataset-plans-history"
    plan_url_name = "dataset-plans"

    version: _Version

    def dispatch(self, request, *args, **kwargs):
        self.version = get_object_or_404(_Version, pk=kwargs.get("version_id"))
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.version.dataset)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["dataset"] = self.dataset
        context["version"] = self.version
        context["can_view_members"] = has_perm(self.request.user, Action.VIEW, Representative, self.dataset)
        context["changes"] = version_changes(self.version)

        return context

    def get_history_object(self):
        return self.dataset

    def get_detail_object(self):
        return self.dataset

    def get_plan_object(self):
        return self.dataset

    def get_structure_url(self):
        return reverse(
            "version-list",
            kwargs={
                "pk": self.dataset.pk,
            },
        )


class DatasetStructureUMLView(
    DatasetBreadcrumbsMixin, PermissionRequiredMixin, HistoryMixin, DatasetStructureMixin, PlanMixin, TemplateView
):
    detail_url_name = "dataset-detail"
    history_url_name = "dataset-structure-history"
    plan_url_name = "dataset-plans"
    breadcrumb_title = _("UML diagrama")

    def get_template_names(self) -> str:
        if "expanded" in self.request.GET:
            return "vitrina/structure/uml_diagram_expanded.html"
        return "vitrina/structure/uml_diagram.html"

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        self.object = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        if not self.has_permission():
            return self.handle_no_permission()

        return super().dispatch(request, *args, **kwargs)

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not self.models:
            messages.warning(request, _("Nerasta struktūra pasirinktai struktūros versijai."))
            return redirect(self.get_structure_url())

        self.uml_diagram, _created = UMLDiagram.objects.get_or_create(metadata_version=self.metadata_version)

        if self.uml_diagram.status == UMLDiagramStatus.OUTDATED:
            self.uml_diagram.initiate_update()
        elif request.GET.get("download") == "mmd" and self.uml_diagram.status == UMLDiagramStatus.UP_TO_DATE:
            filename = self.dataset.name.split("/")[-1] or f"uml-{self.dataset.pk}"
            response = HttpResponse(self.uml_diagram.mermaid or "", content_type="text/plain; charset=utf-8")
            response["Content-Disposition"] = f'attachment; filename="{filename}.mmd"'
            return response

        return super().get(request, *args, **kwargs)

    def has_permission(self) -> bool:
        return has_perm(self.request.user, Action.VIEW, self.object)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("'{0}' struktūros UML diagrama").format(self.dataset)
        context["publish_button"] = flag_enabled("publish_button", request=self.request)
        context["selected_version"] = self.metadata_version
        context["is_disabled"] = not self.metadata_version.is_draft() if self.metadata_version else True
        context["versions"] = _Version.objects.filter(dataset=self.dataset).order_by("version")
        context["dataset"] = self.dataset
        context["can_view_members"] = has_perm(
            self.request.user,
            Action.VIEW,
            Representative,
            self.object,
        )
        context["can_manage_structure"] = self.can_manage_structure
        context["version_id"] = self.metadata_version.pk if self.metadata_version else None
        context["uml_diagram"] = self.uml_diagram
        context["has_structure"] = bool(self.models)
        return context

    def get_structure_url(self) -> str:
        if self.metadata_version:
            return reverse(
                "dataset-structure",
                kwargs={"pk": self.dataset.pk, "version_id": self.metadata_version.pk},
            )
        else:
            return reverse(
                "dataset-structure-no-version",
                kwargs={
                    "pk": self.dataset.pk,
                },
            )

    def get_history_url(self) -> str:
        if self.metadata_version:
            return reverse(
                "dataset-structure-history",
                kwargs={"pk": self.dataset.pk, "version_id": self.metadata_version.pk},
            )
        else:
            return reverse(
                "dataset-structure-history-no-version",
                kwargs={
                    "pk": self.dataset.pk,
                },
            )

    def get_breadcrumbs(self) -> List[Crumb]:
        crumbs = self.dataset_hierarchy(self.dataset)
        crumbs.append(Crumb(title=self.metadata_version.title, url=self.get_structure_url()))
        crumbs.append(Crumb(title=self.breadcrumb_title, url=None, is_current=True))
        return crumbs


class ModelScopeCreateView(PermissionRequiredMixin, CreateView):
    model = Metadata
    template_name = "base_form.html"
    form_class = ModelScopeForm

    dataset: Dataset
    model_obj: ModelRow

    def dispatch(self, request, *args, **kwargs) -> HttpResponse:
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        allowed_visibility_model = get_allowed_visibilities(self.request.user, self.dataset, Action.STRUCTURE)
        self.model_obj = model_row_named(self.metadata_version, self.kwargs.get("model"))
        if self.model_obj is None or not _is_visible(self.model_obj.element.visibility, allowed_visibility_model):
            raise Http404("No Model matches the given query.")
        if self.metadata_version and not self.metadata_version.is_draft():
            messages.error(request, _("Negalima kurti naujo duomenų lauko, kai versijos būsena nėra juodraštis."))
            return redirect(self.model_obj.get_absolute_url())
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self) -> bool:
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def form_valid(self, form) -> HttpResponse:
        ensure_dataset_header(self.metadata_version)
        legacy_model = _legacy_object(self.metadata_version, Model, self.model_obj.uuid)
        self.object: Metadata = form.save(commit=False)
        self.object.metadata_version = self.metadata_version
        self.object.uuid = str(uuid.uuid4())
        self.object.dataset = self.dataset
        self.object.version = 1
        self.object.level_given = self.object.level
        if self.object.prepare:
            self.object.prepare_ast = spinta_adapter.parse_expression(self.object.prepare)
        else:
            self.object.prepare_ast = ""

        # A copy has no legacy model, so the scope gets no legacy row (D-044).
        if legacy_model is not None:
            self.object.object = ModelScope.objects.create(model=legacy_model, metadata_version=self.metadata_version)
            self.object.save()
        # The legacy row and the scope row share the uuid, so the scope routes find the legacy row (D-008, D-012).
        language = get_language() or settings.LANGUAGE_CODE
        add_element(
            self.metadata_version,
            ModelScopeElement,
            {
                "name": self.object.ref,
                "ref": self.object.ref,
                "model_uuid": self.model_obj.uuid,
                "level_given": self.object.level_given,
                "prepare": self.object.prepare,
                "uri": "",
                "access": "",
                "title": {language: self.object.title or ""},
                "description": {language: self.object.description or ""},
            },
            element_uuid=self.object.uuid,
        )

        if legacy_model is not None:
            legacy_model.update_level()
        self.dataset.update_level()

        return redirect(self.model_obj.get_absolute_url())

    def get_breadcrumbs(self) -> List[Crumb]:
        crumbs = self.dataset_hierarchy(dataset=self.dataset)
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse("dataset-structure", args=[self.dataset.pk, self.metadata_version.pk]),
            )
        )
        crumbs.append(
            Crumb(
                title=self.model_obj.title or self.model_obj.name,
                url=reverse("model-structure", args=[self.dataset.pk, self.metadata_version.pk, self.model_obj.name]),
            )
        )
        crumbs.append(Crumb(title=_("Duomenų leidimo pridėjimas"), url=None, is_current=True))
        return crumbs

    def get_context_data(self, **kwargs) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["current_title"] = _("Duomenų leidimo pridėjimas")
        return context

    def get_form_kwargs(self) -> dict[str, Any]:
        kwargs = super().get_form_kwargs()
        kwargs["dataset"] = self.dataset
        kwargs["user"] = self.request.user
        kwargs["version"] = self.metadata_version
        kwargs["model_uuid"] = self.model_obj.uuid
        return kwargs


class _ModelScopeMixin(PermissionRequiredMixin):
    """A scope of the model in the URL, by its name (spec 6.9). The legacy row is the write handle (D-008)."""

    dataset: Dataset
    metadata_version: _Version
    model_obj: ModelRow
    scope: ModelScopeElement

    def _resolve(self, kwargs) -> None:
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("pk"))
        self.metadata_version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset=self.dataset)
        self.model_obj = model_row_named(self.metadata_version, kwargs.get("model"))
        if self.model_obj is None:
            raise Http404("No Model matches the given query.")
        self.scope = scope_element(self.metadata_version, self.model_obj.uuid, kwargs.get("scope"))
        if self.scope is None:
            raise Http404("No Scope matches the given query.")

    def has_permission(self) -> bool:
        return has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)

    def _model_url(self) -> str:
        return _model_url(self.metadata_version, self.model_obj.name)


class ModelScopeUpdateView(_ModelScopeMixin, UpdateView):
    model = Metadata
    form_class = ModelScopeForm
    template_name = "base_form.html"

    def dispatch(self, request, *args, **kwargs) -> HttpResponse:
        self._resolve(kwargs)
        if not self.metadata_version.is_draft():
            messages.error(request, _("Negalima redaguoti, kai versijos būsena nėra juodraštis."))
            return redirect(self._model_url())
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None) -> Metadata | None:
        return _legacy_metadata(self.metadata_version, ModelScope, self.scope.uuid)  # None on a copy (D-044)

    def get_form_kwargs(self) -> dict[str, Any]:
        kwargs = super().get_form_kwargs()
        kwargs["dataset"] = self.dataset
        kwargs["user"] = self.request.user
        kwargs["version"] = self.metadata_version
        kwargs["model_uuid"] = self.model_obj.uuid
        kwargs["current"] = self.scope.name
        if self.object is None:  # no legacy row: the form shows the scope row (D-008)
            kwargs["initial"] = {
                "ref": self.scope.ref,
                "prepare": self.scope.prepare,
                "title": self.scope.title,
                "description": self.scope.description,
            }
        return kwargs

    @transaction.atomic
    def form_valid(self, form) -> HttpResponse:
        legacy = self.object
        self.object: Metadata = form.save(commit=False)
        if not self.object.title:
            self.object.title = self.object.ref
        if self.object.prepare:
            self.object.prepare_ast = spinta_adapter.parse_expression(self.object.prepare)
        else:
            self.object.prepare_ast = ""
        if legacy is not None:
            self.object.save()
        language = get_language() or settings.LANGUAGE_CODE
        edit_element(
            self.metadata_version,
            self.scope.uuid,
            {
                "name": self.object.ref,
                "ref": self.object.ref,
                "prepare": self.object.prepare,
                "title": {language: self.object.title},
                "description": {language: self.object.description or ""},
            },
        )
        return redirect(self._model_url())


class ModelScopeDeleteView(_ModelScopeMixin, DeleteView):
    model = ModelScope
    template_name = "confirm_delete.html"

    def dispatch(self, request, *args, **kwargs) -> HttpResponse:
        self._resolve(kwargs)
        if not self.metadata_version.is_draft():
            messages.error(request, _("Negalima ištrinti, kai versijos būsena nėra juodraštis."))
            return redirect(self._model_url())
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None) -> ModelScope | None:
        metadata = _legacy_metadata(self.metadata_version, ModelScope, self.scope.uuid)
        return metadata.object if metadata else None  # None on a copy: no legacy row (D-044)

    def get_context_data(self, **kwargs) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["object"] = self.scope.ref or self.scope.name
        return context

    def get_success_url(self) -> str:
        return self._model_url()

    def form_valid(self, form) -> HttpResponse:
        model = self.object.model if self.object is not None else None
        with transaction.atomic():
            if self.object is not None:
                response = super().form_valid(form)
            else:
                response = redirect(self.get_success_url())
            delete_element(self.metadata_version, self.scope.uuid)
        if model is not None:
            model.save()
        return response


class ModelScopeDetailView(_ModelScopeMixin, DatasetBreadcrumbsMixin, TemplateView):
    template_name = "vitrina/structure/scope_detail.html"

    def dispatch(self, request, *args, **kwargs) -> HttpResponse:
        self._resolve(kwargs)
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self) -> bool:
        return has_perm(self.request.user, Action.VIEW, self.dataset)

    def get_breadcrumbs(self) -> List[Crumb]:
        structure_title = (
            self.metadata_version.external_version if self.metadata_version.external_version else _("Juodraštis")
        )
        crumbs = self.dataset_hierarchy(self.dataset, include_home=True, make_current=False)
        crumbs.append(
            Crumb(
                title=structure_title,
                url=reverse(
                    "dataset-structure", kwargs={"pk": self.dataset.pk, "version_id": self.metadata_version.pk}
                ),
            )
        )
        crumbs.append(
            Crumb(
                title=self.model_obj.title or self.model_obj.name,
                url=reverse("model-structure", args=[self.dataset.pk, self.metadata_version.pk, self.model_obj.name]),
            )
        )
        crumbs.append(Crumb(title=self.scope.ref or self.scope.name, url=None, is_current=True))
        return crumbs

    def get_context_data(self, **kwargs) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        can_manage = has_perm(self.request.user, Action.STRUCTURE, Dataset, self.dataset)
        context.update(
            {
                "dataset": self.dataset,
                "version_id": self.metadata_version.pk,
                "version_pk": self.metadata_version.pk,
                "external_version": self.metadata_version.external_version,
                "model": self.model_obj,
                "models": _structure_models(self.metadata_version, self.request.user, self.dataset, can_manage),
                "scopes": scope_elements(self.metadata_version, self.model_obj.uuid),
                "show_scopes": True,
                "props": _shown_props(
                    self.metadata_version, self.request.user, self.dataset, self.model_obj, can_manage
                ),
                "show_props": True,
                "scope": self.scope,
                "can_manage_structure": can_manage,
                "is_disabled": not self.metadata_version.is_draft(),
                "structure_url": reverse(
                    "dataset-structure", kwargs={"pk": self.dataset.pk, "version_id": self.metadata_version.pk}
                ),
                "detail_url": reverse("dataset-detail", args=[self.dataset.pk]),
                "detail_url_name": "dataset-detail",
                "child_resources_url": reverse("dataset-child-resources", args=[self.dataset.pk]),
                "history_url": reverse("dataset-history", args=[self.dataset.pk]),
                "can_manage_history": has_perm(self.request.user, Action.HISTORY_VIEW, self.dataset),
                "plan_url": reverse("dataset-plans", args=[self.dataset.pk]),
                "plan_url_name": "dataset-plans",
                "can_view_members": has_perm(self.request.user, Action.VIEW, Representative, self.dataset),
            }
        )
        return context


def _follow_manifest_job(version: _Version) -> Manifest | None:
    """The Manifest the status pages follow. Starts the job when it is missing or stale after a finished job (6.5)."""
    manifest = Manifest.objects.filter(version=version).first()
    if manifest is None or (manifest.stale and manifest.state == ManifestState.DONE):
        start_manifest_job(version)
        manifest = Manifest.objects.filter(version=version).first()
    return manifest


def _manifest_finished(manifest: Manifest | None) -> bool:
    return manifest is None or (manifest.state == ManifestState.DONE and not manifest.stale)


MANIFEST_PROGRESS = {
    ManifestState.QUEUED: 0,
    ManifestState.RESOLVING: 33,
    ManifestState.CHECKING: 67,
    ManifestState.DONE: 100,
}
QUEUE_WARNING_SECONDS = 60


def _manifest_progress(manifest: Manifest | None) -> dict:
    """Progress of the job: percent, seconds in the current state, and whether it waits in the queue too long."""
    if manifest is None or manifest.state not in MANIFEST_PROGRESS:
        return {"progress": None, "seconds_in_state": None, "waiting": False}
    seconds = int((timezone.now() - manifest.state_at).total_seconds()) if manifest.state_at else None
    return {
        "progress": MANIFEST_PROGRESS[manifest.state],
        "seconds_in_state": seconds,
        "waiting": manifest.state == ManifestState.QUEUED and seconds is not None and seconds >= QUEUE_WARNING_SECONDS,
    }


class _VersionManifestMixin(PermissionRequiredMixin):
    version: _Version

    def dispatch(self, request, *args, **kwargs):
        self.version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset_id=kwargs.get("pk"))
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.version.dataset)

    def get_next_url(self) -> str:
        next_url = self.request.GET.get("next", "")
        if url_has_allowed_host_and_scheme(next_url, allowed_hosts={self.request.get_host()}):
            return next_url
        return self.version.get_absolute_url()


class VersionManifestStatusView(_VersionManifestMixin, TemplateView):
    """Shows the post-processing job of a version. The page polls its state and goes to `next` when done (spec 6.5)."""

    template_name = "vitrina/structure/manifest_status.html"

    def get(self, request, *args, **kwargs):
        if _manifest_finished(_follow_manifest_job(self.version)):
            return redirect(self.get_next_url())
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        manifest = Manifest.objects.filter(version=self.version).first()
        context.update(
            {
                "dataset": self.version.dataset,
                "version": self.version,
                "manifest": manifest,
                "is_failed": manifest.state == ManifestState.FAILED,
                **_manifest_progress(manifest),
                "next_url": self.get_next_url(),
                "state_url": reverse(
                    "version-manifest-state",
                    kwargs={"pk": self.version.dataset_id, "version_id": self.version.pk},
                ),
                "retry_url": reverse(
                    "version-manifest-retry",
                    kwargs={"pk": self.version.dataset_id, "version_id": self.version.pk},
                ),
            }
        )
        return context


class VersionManifestStateView(_VersionManifestMixin, View):
    """The state of the post-processing job as JSON, polled by the status page (spec 6.5)."""

    def get(self, request, *args, **kwargs):
        manifest = _follow_manifest_job(self.version)
        return JsonResponse(
            {
                "state": manifest.state if manifest else None,
                "state_label": manifest.get_state_display() if manifest else "",
                "is_failed": manifest is not None and manifest.state == ManifestState.FAILED,
                "error": manifest.error if manifest else None,
                **_manifest_progress(manifest),
                "ready": _manifest_finished(manifest),
                "next_url": self.get_next_url(),
            }
        )


class VersionManifestRetryView(PermissionRequiredMixin, View):
    """Starts a new post-processing job after a failed one (spec 6.5)."""

    version: _Version

    def dispatch(self, request, *args, **kwargs):
        self.version = get_object_or_404(_Version, pk=kwargs.get("version_id"), dataset_id=kwargs.get("pk"))
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.VIEW, self.version.dataset)

    def post(self, request, *args, **kwargs):
        start_manifest_job(self.version)
        status_url = reverse(
            "version-manifest-status", kwargs={"pk": self.version.dataset_id, "version_id": self.version.pk}
        )
        if next_url := request.GET.get("next"):
            status_url = f"{status_url}?{urlencode({'next': next_url})}"
        return redirect(status_url)
