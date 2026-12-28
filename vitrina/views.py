from collections import Counter, defaultdict
from typing import Type, Any
from importlib.metadata import version, PackageNotFoundError
import json
import logging
from urllib.parse import urlsplit, urlparse, urlunparse

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.paginator import Paginator
from django.db.models import Model, QuerySet, Prefetch
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.forms import BaseFormSet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render, get_object_or_404
from django.urls import reverse
from django.views.generic import TemplateView
from django.views.generic.base import TemplateResponseMixin, ContextMixin
from django.views.generic.edit import ProcessFormView
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from reversion.models import Version, Revision

from vitrina.classifiers.models import Category
from vitrina.datasets.models import Dataset
from vitrina.projects.services import get_projects
from vitrina.orgs.models import Organization, Representative
from vitrina.statistics.models import StatRoute
from vitrina.statistics.services import get_chart_data_for_route
from vitrina.users.models import User
from vitrina.orgs.services import has_perm, Action
from vitrina.utils import RevisionComment
from vitrina.history import VersionDiff, build_diffs, group_versions, load_objects, merge_diffs, version_model


def home(request):
    cards_limit = 3
    coordinator_count = (
        User.objects.select_related("representative")
        .filter(representative__role__in=Representative.COORDINATOR_ROLES)
        .distinct("representative__user")
        .count()
    )
    manager_count = (
        User.objects.select_related("representative")
        .filter(representative__role__in=Representative.MANAGER_ROLES)
        .exclude(representative__role__in=Representative.COORDINATOR_ROLES)
        .distinct("representative__user")
        .count()
    )
    user_count = User.objects.exclude(
        representative__role__in=Representative.COORDINATOR_ROLES + Representative.MANAGER_ROLES
    ).count()

    geoportal_catalog = Dataset.objects.filter(pk=settings.GEOPORTAL_ID).first()

    stat_chart_data = []
    stat_routes = StatRoute.objects.filter(featured=True).order_by("order")
    for stat_route in stat_routes:
        parsed_url = urlparse(stat_route.url)
        stat_route.url = urlunparse(("", "", parsed_url.path, parsed_url.params, parsed_url.query, ""))
        chart_data = get_chart_data_for_route(request, stat_route.url)

        stat_chart_data.append(
            {
                "canvas_id": f"chart-{stat_route.pk}",
                "data": chart_data,
            }
        )

    return render(
        request,
        "landing.html",
        {
            "counts": {
                "dataset": Dataset.restricted.for_user(request.user).count(),
                "organization": Organization.public.count(),
                "project": get_projects(request.user, approved_only=False).count(),
                "coordinators": coordinator_count,
                "managers": manager_count,
                "users": user_count,
            },
            "categories": (Category.objects.filter(featured=True).order_by("title")),
            "thematic_categories": (Category.objects.filter(thematic=True).order_by("title")),
            "projects": get_projects(request.user, limit=cards_limit, require_images=True),
            "stat_routes": stat_routes,
            "stat_chart_data": stat_chart_data,
            "geoportal_catalog": geoportal_catalog,
        },
    )


class PlanMixin:
    object: Model
    plan_url_name = None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "plan_url_name": self.get_plan_url_name(),
                "plan_url": self.get_plan_url(),
            }
        )
        return context

    def get_plan_url_name(self):
        return self.plan_url_name

    def get_plan_url(self):
        obj = self.get_plan_object()
        url_name = self.get_plan_url_name()
        return reverse(url_name, args=[obj.pk])

    def get_plan_object(self):
        return self.object


class HistoryView(PermissionRequiredMixin, TemplateView):
    template_name = "history.html"
    model: Type[Model] = None
    detail_url_name = None
    history_url_name = None
    tabs_template_name: str
    paginate_by = 20
    collapse_limit = 20

    object: Model

    def dispatch(self, request, *args, **kwargs):
        object_id = self.kwargs.get("pk")
        self.object = get_object_or_404(self.model, pk=object_id)
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.HISTORY_VIEW, self.object)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        paginator = Paginator(self.get_revisions(), self.paginate_by)
        page_obj = paginator.get_page(self.request.GET.get("page"))

        context.update(
            {
                "detail_url_name": self.get_detail_url_name(),
                "history_url_name": self.get_history_url_name(),
                "detail_url": self.get_detail_url(),
                "child_resources_url": self.get_child_resources_url(),
                "history_url": self.get_history_url(),
                "history": self.get_history_list(page_obj.object_list),
                "can_manage_history": has_perm(
                    self.request.user,
                    Action.HISTORY_VIEW,
                    self.get_history_object(),
                ),
                "tabs_template_name": self.tabs_template_name,
                "page_obj": page_obj,
            }
        )

        return context

    def can_view_changes(self) -> bool:
        return False

    def can_show_version_data(self, model: type[Model], fields: dict) -> bool:
        return True

    def get_history_list(self, revisions: QuerySet[Revision]) -> list[dict[str, Any]]:
        revisions = list(revisions)
        can_view_changes = self.can_view_changes()
        grouped = {revision.pk: group_versions(list(revision.version_set.all())) for revision in revisions}
        collapsed = {
            revision_pk: self.get_collapsed_counts(groups) if can_view_changes else {}
            for revision_pk, groups in grouped.items()
        }
        diffs = None
        if can_view_changes:
            diffs = build_diffs(
                [
                    version
                    for revision_pk, groups in grouped.items()
                    for (model, _), versions in groups.items()
                    if model not in collapsed[revision_pk]
                    for version in versions
                ],
                self.can_show_version_data,
            )
        objects_by_key = self.get_objects(grouped, collapsed)

        history = []
        for revision in revisions:
            entry = {
                "date": revision.date_created,
                "user": revision.user,
                "action": {
                    "comment": self.prep_comment_for_display(revision.comment),
                    "objects": self.prep_versions_for_display(
                        grouped[revision.pk], diffs, collapsed[revision.pk], objects_by_key
                    ),
                    "collapsed": [
                        f"{model._meta.verbose_name_plural} ({count})"
                        for model, count in collapsed[revision.pk].items()
                    ],
                },
            }
            history.append(entry)
        return history

    def get_collapsed_counts(self, groups: dict[tuple[type[Model], str], list[Version]]) -> dict[type[Model], int]:
        counts = Counter(model for model, _ in groups)
        return {model: count for model, count in counts.items() if count > self.collapse_limit}

    @staticmethod
    def get_objects(
        grouped: dict[int, dict[tuple[type[Model], str], list[Version]]],
        collapsed: dict[int, dict[type[Model], int]],
    ) -> dict[tuple[type[Model], str], Model]:
        object_ids = defaultdict(set)
        for revision_pk, groups in grouped.items():
            for model, object_id in groups:
                if model not in collapsed[revision_pk]:
                    object_ids[model].add(object_id)
        return {
            (model, str(pk)): obj for model, ids in object_ids.items() for pk, obj in load_objects(model, ids).items()
        }

    @staticmethod
    def is_own_version(version: Version, model: type[Model], object_id: str) -> bool:
        return version_model(version) is model and str(version.object_id) == object_id

    def prep_versions_for_display(
        self,
        groups: dict[tuple[type[Model], str], list[Version]],
        diffs: dict[int, VersionDiff] | None,
        collapsed: dict[type[Model], int],
        objects_by_key: dict[tuple[type[Model], str], Model],
    ) -> list[tuple[str, str | None, VersionDiff | None]]:
        objects = []
        for (model, object_id), versions in groups.items():
            if model in collapsed:
                continue
            own = next((version for version in versions if self.is_own_version(version, model, object_id)), None)
            obj = objects_by_key.get((model, object_id))
            if own:
                repr_ = own.object_repr
            else:
                repr_ = str(obj) if obj is not None else versions[0].object_repr
            url = obj.get_absolute_url() if obj is not None and hasattr(obj, "get_absolute_url") else None

            diff = None
            if diffs is not None:
                diff = merge_diffs(
                    diffs.get(own.pk) if own else None,
                    [diffs[version.pk] for version in versions if version is not own and version.pk in diffs],
                )
            objects.append((repr_, url, diff))
        return objects

    def prep_comment_for_display(self, comment: str) -> str:
        try:
            revision_comment = RevisionComment.from_json(comment)
            return f"{revision_comment.action}({revision_comment.kwargs})"
        except (json.JSONDecodeError, ValueError, TypeError):
            return (
                self.model.HISTORY_MESSAGES.get(comment)
                if (hasattr(self.model, "HISTORY_MESSAGES") and self.model.HISTORY_MESSAGES.get(comment))
                else comment
            )

    def get_revisions(self) -> QuerySet[Revision]:
        versions = self.get_history_objects()
        return (
            Revision.objects.filter(version__in=self.get_history_objects())
            .distinct()
            .order_by("-date_created")
            .prefetch_related(Prefetch("version_set", queryset=versions))
        )

    def get_detail_url_name(self):
        return self.detail_url_name

    def get_history_url_name(self):
        return self.history_url_name

    def get_child_resources_url(self):
        obj = self.get_detail_object()
        return reverse("dataset-child-resources", args=[obj.pk])

    def get_detail_url(self):
        obj = self.get_detail_object()
        url_name = self.get_detail_url_name()
        return reverse(url_name, args=[obj.pk])

    def get_history_url(self):
        obj = self.get_history_object()
        url_name = self.get_history_url_name()
        return reverse(url_name, args=[obj.pk])

    def get_history_object(self):
        return self.object

    def get_detail_object(self):
        return self.object

    def get_history_objects(self) -> QuerySet[Version]:
        return Version.objects.get_for_object(self.get_history_object())


class HistoryMixin:
    detail_url_name = None
    history_url_name = None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "detail_url_name": self.get_detail_url_name(),
                "history_url_name": self.get_history_url_name(),
                "detail_url": self.get_detail_url(),
                "child_resources_url": self.get_child_resources_url(),
                "history_url": self.get_history_url(),
                "can_manage_history": has_perm(
                    self.request.user,
                    Action.HISTORY_VIEW,
                    self.get_history_object(),
                ),
            }
        )
        return context

    def get_detail_url_name(self):
        return self.detail_url_name

    def get_history_url_name(self):
        return self.history_url_name

    def get_detail_url(self):
        obj = self.get_detail_object()
        url_name = self.get_detail_url_name()
        return reverse(url_name, args=[obj.pk])

    def get_child_resources_url(self):
        obj = self.get_detail_object()
        return reverse("dataset-child-resources", args=[obj.pk])

    def get_history_url(self) -> str:
        obj = self.get_history_object()
        return reverse(self.get_history_url_name(), args=[obj.pk])

    def get_history_object(self):
        return self.object

    def get_detail_object(self):
        return self.object


class ChartMixin:
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        return context


class FormsetView(TemplateResponseMixin, ContextMixin, ProcessFormView):
    success_url = None

    def setup(self, request: HttpRequest, *args: Any, **kwargs: Any) -> None:
        super().setup(request, *args, **kwargs)

    def get_formset_kwargs(self) -> dict:
        formset_kwargs = {}
        if self.request.method in ("POST", "PUT"):
            formset_kwargs = {"data": self.request.POST, "files": self.request.FILES}

        return formset_kwargs

    def get_formset(self) -> BaseFormSet:
        raise ImproperlyConfigured("get_formset method must be implemented")

    def get_context_data(self, **kwargs):
        if "formset" not in kwargs:
            kwargs["formset"] = self.get_formset()
        return super().get_context_data(**kwargs)

    def get_success_url(self) -> str:
        if not self.success_url:
            raise ImproperlyConfigured("No URL to redirect to. Provide a success_url.")
        return str(self.success_url)

    def formset_valid(self, formset: BaseFormSet) -> HttpResponse:
        return HttpResponseRedirect(self.get_success_url())

    def formset_invalid(self, formset: BaseFormSet) -> HttpResponse:
        return self.render_to_response(self.get_context_data(formset=formset))

    def post(self, request, *args, **kwargs) -> HttpResponse:
        formset = self.get_formset()
        if formset.is_valid():
            return self.formset_valid(formset)
        else:
            return self.formset_invalid(formset)


def version_view(request):
    try:
        app_version = version("vitrina")
    except PackageNotFoundError:
        app_version = "unknown"

    return JsonResponse({"version": app_version})


csp_logger = logging.getLogger("vitrina.csp")

# Each unique finding is logged once per process. A report-only rollout on a public site
# would otherwise repeat the same violation on every page view; the cap also bounds both
# log volume and memory while the policy runs unattended.
_seen_csp_violations: set[tuple[str, str, str]] = set()
MAX_LOGGED_CSP_VIOLATIONS = 500


def _clean_csp_field(value: Any, limit: int = 200) -> str:
    """Make a browser-supplied report field safe to log: no CR/LF (log-forging) and bounded."""
    return str(value).replace("\r", " ").replace("\n", " ")[:limit]


@csrf_exempt
@require_POST
def csp_report_view(request: HttpRequest) -> HttpResponse:
    """Collect Content-Security-Policy violation reports sent by browsers (report-uri).

    Browsers post these without a CSRF token, hence the exemption. For a POST the view
    never raises and answers 204 — a malformed, oversized or unexpected body is simply
    ignored. (Non-POST requests get 405 from @require_POST.)
    """
    try:
        payload = json.loads(request.body[:10000].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return HttpResponse(status=204)

    report = payload.get("csp-report", payload) if isinstance(payload, dict) else None
    if not isinstance(report, dict):
        return HttpResponse(status=204)

    directive = _clean_csp_field(report.get("effective-directive") or report.get("violated-directive") or "?")
    blocked = _clean_csp_field(report.get("blocked-uri") or "?")
    page = _clean_csp_field(urlsplit(str(report.get("document-uri") or "")).path)

    key = (directive, blocked, page)
    if key in _seen_csp_violations or len(_seen_csp_violations) >= MAX_LOGGED_CSP_VIOLATIONS:
        return HttpResponse(status=204)

    _seen_csp_violations.add(key)
    csp_logger.warning("CSP violation: directive=%s blocked=%s page=%s", directive, blocked, page)
    return HttpResponse(status=204)
