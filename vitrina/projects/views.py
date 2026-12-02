import logging
import secrets

from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.forms import BaseForm
from django.http import HttpResponseRedirect, HttpResponse
from django.http.response import HttpResponseBase
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import (
    ListView,
    CreateView,
    UpdateView,
    DetailView,
    TemplateView,
    View,
)
from django.views.generic.edit import DeleteView
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.urls import reverse
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.mixins import PermissionRequiredMixin
from reversion.models import Version

import requests

from vitrina.api.models import ApiKey, ApiScope
from vitrina.api.oauth import OAuthClientManagement
from vitrina.api.services import get_auth_session
from vitrina.comments.helpers import (
    NEW_COMMENT,
    create_subscription,
    create_task,
    send_mail_and_create_tasks_for_subs,
)
from vitrina.comments.models import Comment
from vitrina.datasets.models import Dataset
from vitrina.messages.models import Subscription
from vitrina.orgs.forms import ProjectApiKeyRegenerateForm
from vitrina.orgs.services import has_perm, Action, hash_api_key
from vitrina.projects.forms import ProjectForm, ProjectReviewForm, ClientCreateForm, ClientScopeCreateForm
from vitrina.projects.models import Project, UseCaseClient, UseCaseClientScope
from vitrina.settings import SPINTA_SERVER_URL
from vitrina.smart_contracts import AgreementStatuses
from vitrina.smart_contracts.models import AgreementScope, Agreement, AgreementFile
from vitrina.structure.element_reads import ACCESS_PUBLIC, access_level, current_header_names, current_property_elements
from vitrina.tasks.models import Task
from vitrina.views import HistoryView
from vitrina.helpers import get_current_domain
from vitrina.projects.services import (
    can_manage_projects,
    can_update_project,
    can_view_project,
    get_projects,
    can_manage_clients,
    can_view_clients,
    can_view_history,
    can_manage_datasets,
)
from vitrina.smart_contracts.permissions import can_view_agreements
from vitrina.reversion_utils import get_version_ids, VersionRelationSpec


logger = logging.getLogger()


class ProjectViewBaseMixin:
    def setup(self, request, *args, **kwargs):
        self.project = get_object_or_404(Project.public, pk=kwargs["pk"])
        return super().setup(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        project_detail_path = reverse("project-detail", args=[self.project.pk])
        project_detail_link = None if self.request.path == project_detail_path else project_detail_path

        context.update(
            {
                "project": self.project,
                "can_update_project": can_update_project(self.request.user, self.project),
                "can_manage_projects": can_manage_projects(self.request.user),
                "review_form": ProjectReviewForm(self.project),
                "can_view_agreements": can_view_agreements(self.request.user, self.project),
                "can_view_clients": can_view_clients(self.request.user, self.project),
                "can_view_history": can_view_history(self.request.user, self.project),
                "agreement_subpages": [
                    "project-agreement-create",
                    "project-agreement-list",
                    "project-agreement-detail",
                    "agreement-generate-pdf",
                    "agreement-upload-signed-adoc",
                ],
                "client_subpages": [
                    "project-clients",
                    "project-clients-create",
                    "project-clients-update",
                    "project-clients-detail",
                    "project-clients-delete",
                    "project-clients-scopes-create",
                    "project-clients-scopes-detail-toggle",
                ],
                "parent_links": {
                    reverse("home"): _("Pradžia"),
                    reverse("project-list"): _("Panaudojimo atvejai"),
                    project_detail_link: self.project.title,
                },
            }
        )

        return context


class ProjectListView(ListView):
    model = Project
    template_name = "vitrina/projects/list.html"
    paginate_by = 20

    def get_queryset(self):
        return get_projects(self.request.user, approved_only=False)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            None: _("Panaudojimo atvejai"),
        }
        return context


class ProjectDetailView(ProjectViewBaseMixin, PermissionRequiredMixin, DetailView):
    model = Project
    template_name = "vitrina/projects/detail.html"
    detail_url_name = "project-detail"
    history_url_name = "project-history"

    def has_permission(self):
        return can_view_project(self.request.user, self.project)


class ProjectCreateView(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    model = Project
    form_class = ProjectForm
    template_name = "base_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def has_permission(self):
        return has_perm(self.request.user, Action.CREATE, Project)

    def form_valid(self, form):
        self.object = form.save(commit=True)
        self.object.user = self.request.user
        self.object.status = Project.CREATED
        self.object.save()
        Task.objects.create(
            title=f"Užregistruotas naujas panaudojimo atvejis: {ContentType.objects.get_for_model(self.object)}, id: {self.object.pk}",
            description="Portale užregistruotas naujas panaudojimo atvejis.",
            content_type=ContentType.objects.get_for_model(self.object),
            object_id=self.object.pk,
            status=Task.CREATED,
            user=self.request.user,
            type=Task.REQUEST,
        )

        Subscription.objects.create(
            user=self.request.user,
            content_type=ContentType.objects.get_for_model(Project),
            object_id=self.object.pk,
            sub_type=Subscription.PROJECT,
            email_subscribed=True,
            project_update_sub=True,
            project_comments_sub=True,
        )
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data["current_title"] = _("Panaudojimo atvejo registracija")
        return context_data


class ProjectUpdateView(LoginRequiredMixin, PermissionRequiredMixin, UpdateView):
    queryset = Project.public.all()
    form_class = ProjectForm
    template_name = "base_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def dispatch(self, request, *args, **kwargs):
        project = self.get_object()
        if project.agreements.exists():
            messages.error(
                request,
                _("Negalima redaguoti panaudojimo atvejo, kuris turi sugeneruotų sutarčių."),
            )
            return redirect("project-detail", pk=project.pk)
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        project = self.get_object()
        return can_update_project(self.request.user, project)

    def form_valid(self, form):
        self.object = form.save()
        sub_ct = ContentType.objects.get_for_model(self.object)
        subs = Subscription.objects.filter(
            sub_type=Subscription.PROJECT,
            content_type=sub_ct,
            object_id=self.object.id,
            project_update_sub=True,
        )
        if self.object.user is not None:
            subs = subs.exclude(user=self.object.user)

        sub_email_list = []
        for sub in subs:
            Task.objects.create(
                title=f"Atnaujintas panaudojimo atvejis: {self.object}.",
                description=f"Šis panaudojimo atvėjis: {self.object}, buvo atnaujintas.",
                content_type=ContentType.objects.get_for_model(self.object),
                object_id=self.object.pk,
                status=Task.CREATED,
                type=Task.PROJECT,
                user=sub.user,
            )
            if sub.user.email and sub.email_subscribed:
                if sub.user.organization:
                    orgs = [sub.user.organization] + list(sub.user.organization.get_descendants())
                    sub_email_list = [org.email for org in orgs]
                sub_email_list.append(sub.user.email)
        return HttpResponseRedirect(self.get_success_url())

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data["current_title"] = _("Panaudojimo atvejo redagavimas")
        return context_data


class ProjectReviewView(LoginRequiredMixin, ProjectViewBaseMixin, PermissionRequiredMixin, View):
    def has_permission(self):
        return can_manage_projects(self.request.user)

    def post(self, request, pk):
        form = ProjectReviewForm(self.project, request.POST)
        if not form.is_valid():
            messages.error(request, "\n".join(error[0] for error in form.errors.values()))
            return redirect(self.project)

        status = form.cleaned_data["status"]
        comment = Comment.objects.create(
            type=Comment.STATUS,
            status=status,
            body=form.cleaned_data["body"],
            user=request.user,
            content_type=ContentType.objects.get_for_model(self.project),
            object_id=self.project.pk,
            is_public=True,
        )
        self.project.status = status
        self.project.save()
        create_task(NEW_COMMENT, comment.content_type, self.project.pk, request.user, obj=self.project)
        create_subscription(request.user, comment)
        send_mail_and_create_tasks_for_subs(
            NEW_COMMENT,
            comment.content_type,
            self.project.pk,
            request.user,
            f"{get_current_domain(request)}{self.project.get_absolute_url()}",
            obj=self.project,
            text=f"{comment.status_change_text}\n\n{comment.body}".strip(),
        )
        if status == Project.APPROVED:
            messages.success(request, _("Panaudojimo atvejis patvirtintas"))
        else:
            messages.success(request, _("Panaudojimo atvejis atmestas"))
        return redirect(self.project)


class ProjectDeleteView(LoginRequiredMixin, ProjectViewBaseMixin, PermissionRequiredMixin, TemplateView):
    template_name = "confirm_delete.html"

    def has_permission(self):
        return can_manage_projects(self.request.user)

    def dispatch(self, request, *args, **kwargs):
        has_data_access = (
            self.project.agreements.exists()
            or ApiKey.objects.filter(project=self.project).exists()
            or self.project.client_set.exists()
        )
        if self.has_permission() and has_data_access:
            messages.error(
                request,
                _("Negalima ištrinti panaudojimo atvejo, kuris turi sutarčių, API raktų arba klientų."),
            )
            return redirect(self.project)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["object"] = self.project
        context["current_title"] = _("Panaudojimo atvejo ištrynimas")
        return context

    def post(self, request, pk):
        self.project.deleted = True
        self.project.deleted_on = timezone.now()
        self.project.save()
        messages.success(request, _("Panaudojimo atvejis ištrintas"))
        return redirect("project-list")


class ProjectHistoryView(ProjectViewBaseMixin, HistoryView):
    model = Project
    detail_url_name = "project-detail"
    history_url_name = "project-history"
    tabs_template_name = "vitrina/projects/tabs.html"

    def has_permission(self) -> bool:
        return can_view_history(self.request.user, self.project)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_view_agreements"] = can_view_agreements(self.request.user, self.object)
        context["parent_links"].update({None: _("Istorija")})
        return context

    def get_history_objects(self):
        agreement_children = [
            VersionRelationSpec(target_model=AgreementFile, parent_fk=AgreementFile.agreement),
            VersionRelationSpec(target_model=AgreementScope, parent_fk=AgreementScope.agreement),
        ]
        client_children = [
            VersionRelationSpec(target_model=UseCaseClientScope, parent_fk=UseCaseClientScope.use_case_client)
        ]
        project_children = [
            VersionRelationSpec(target_model=Agreement, parent_fk=Agreement.project, nested=agreement_children),
            VersionRelationSpec(target_model=UseCaseClient, parent_fk=UseCaseClient.use_case, nested=client_children),
        ]
        history_objects_ids = get_version_ids(self.project, project_children)
        return Version.objects.filter(id__in=history_objects_ids)


class ProjectDatasetsView(ProjectViewBaseMixin, PermissionRequiredMixin, ListView):
    model = Dataset
    template_name = "vitrina/projects/datasets.html"
    paginate_by = 20

    project: Project
    detail_url_name = "project-detail"
    history_url_name = "project-history"

    def has_permission(self):
        return can_view_project(self.request.user, self.project)

    def get_queryset(self):
        return (
            Dataset.restricted.for_user(self.request.user).filter(project=self.project).select_related("organization")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_remove_datasets"] = not self.project.agreements.exists() and can_manage_datasets(
            self.request.user, self.project
        )
        context["parent_links"].update(
            {
                None: _("Duomenų ištekliai"),
            }
        )
        return context


class ProjectPermissionsView(ProjectViewBaseMixin, PermissionRequiredMixin, TemplateView):
    template_name = "vitrina/projects/permissions.html"

    project: Project
    detail_url_name = "project-detail"
    history_url_name = "project-history"

    def has_permission(self):
        return has_perm(self.request.user, Action.MANAGE_PROJECT_KEYS, self.project)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # todo
        viisp_authorized = True
        context["parent_links"].update(
            {
                reverse("project-detail", args=[self.project.pk]): self.project,
            }
        )

        msg = None
        storage = messages.get_messages(self.request)
        if len(storage._loaded_messages) == 1:
            if storage._loaded_messages[0].level == 20:
                msg = storage._loaded_messages[0]
                del storage._loaded_messages[0]

        apikey_ids = ApiKey.objects.filter(project=self.project).values_list("pk", flat=True)
        scopes = ApiScope.objects.filter(key__in=apikey_ids)
        grouped = {}
        datasets = self.project.datasets.all()
        for sc in scopes:
            grouped.setdefault(sc.dataset, [])
            grouped[sc.dataset].append(sc)
        for d in datasets:
            if d not in grouped:
                grouped.setdefault(d, [])
                grouped[d].append([])
        if msg:
            context["success_message"] = msg
        if apikey_ids:
            context["project_key"] = ApiKey.objects.filter(pk__in=apikey_ids).first()
        context["scopes"] = grouped
        context["viisp_authorized"] = viisp_authorized
        return context


class ProjectPermissionsCreateView(PermissionRequiredMixin, View):
    def dispatch(self, request, *args, **kwargs):
        self.project = get_object_or_404(Project.public, pk=kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(self.request.user, Action.MANAGE_PROJECT_KEYS, self.project)

    def get(self, request, **kwargs):
        project_id = kwargs.get("pk")
        project = self.project
        apikey = ApiKey.objects.filter(project_id=project_id).first()
        permissions = ["_getone", "_getall", "_search", "_changes"]

        datasets = {d.pk: d for d in project.datasets.all()}
        properties = [
            (dataset_id, prop)
            for dataset_id, prop in current_property_elements(datasets)
            if access_level(prop.access) == ACCESS_PUBLIC
        ]

        if apikey:
            scopes = ApiScope.objects.filter(key=apikey)
            url = f"{get_current_domain(self.request)}/projects/{project_id}/permissions/{apikey.pk}"
            for dataset_id, prop in properties:
                code = prop.name
                dataset = datasets[dataset_id]
                for sc in scopes:
                    action = sc.scope.removeprefix("spinta_" + code)
                    if action in permissions:
                        permissions.remove(action)
                if len(permissions) > 0:
                    for p in permissions:
                        ApiScope.objects.create(
                            key=apikey,
                            dataset=dataset,
                            scope="spinta_" + code + p,
                            enabled=None,
                        )
                    Task.objects.create(
                        title="Naujas duomenų leidimo prašymas rinkiniui: {}".format(dataset.title),
                        description=f"Portale prie duomenų rinkinio prašoma suteikti prieigą panaudojimo atvejui:"
                        f" {project.title}." + "<br/><a href=" + url + ">Peržiūrėti leidimus</a>.",
                        organization=dataset.organization,
                        status=Task.CREATED,
                        type=Task.REQUEST,
                    )
        else:
            api_key = secrets.token_urlsafe()
            headers = {"Content-Type": "application/json; charset=utf-8"}
            data = {"secret": api_key, "scopes": []}
            scopes_to_post = []
            error = False
            err_message = ""
            try:
                response = get_auth_session().post(SPINTA_SERVER_URL + "/auth/clients", json=data, headers=headers)
            except requests.exceptions.RequestException as e:
                error = True
                err_message = f"Error adding key for project: {self.project.pk}, {e}"
            else:
                if response.status_code == 200:
                    if "client_id" in response.json() and "client_name" in response.json():
                        new_key = ApiKey.objects.create(
                            api_key=hash_api_key(api_key),
                            client_id=response.json()["client_id"],
                            client_name=response.json()["client_name"],
                            enabled=True,
                            project=self.project,
                        )

                        url = f"{get_current_domain(self.request)}/projects/{self.project.pk}/permissions/{new_key.pk}"

                        names = current_header_names(datasets)
                        for d in datasets.values():
                            if d.pk in names:
                                for p in permissions:
                                    sc = "spinta_" + names[d.pk] + p
                                    ApiScope.objects.create(key=new_key, dataset=d, scope=sc, enabled=None)
                                    scopes_to_post.append(sc)
                                Task.objects.create(
                                    title="Naujas duomenų leidimo prašymas rinkiniui: {}".format(d.title),
                                    description=f"Portale prie duomenų rinkinio prašoma suteikti prieigą panaudojimo"
                                    f" atvejui: {self.project.title}."
                                    f"<br/><a href=" + url + ">Peržiūrėti leidimus</a>.",
                                    organization=d.organization,
                                    status=Task.CREATED,
                                    type=Task.REQUEST,
                                )
                        new_scopes = {"scopes": scopes_to_post}
                        try:
                            resp = get_auth_session().patch(
                                SPINTA_SERVER_URL + "/auth/clients/" + response.json()["client_id"],
                                json=new_scopes,
                                headers=headers,
                            )
                        except requests.exceptions.RequestException as e:
                            error = True
                            err_message = f"Error updating scopes for apikey with id: {new_key.pk}, {e}"
                        else:
                            if not resp.status_code == 200:
                                error = True
                                err_message = f"Error updating scopes for apikey with id: {new_key.pk}"
                        messages.info(
                            self.request,
                            _(
                                "API raktas rodomas tik vieną kartą, todėl būtina nusikopijuoti."
                                " Sukurtas raktas: " + api_key
                            ),
                        )
            if error:
                logger.warning(err_message)
                messages.error(self.request, _("Saugant API raktą įvyko klaida."))
        return redirect(reverse("project-permissions", args=[self.project.pk]))


class ProjectPermissionsToggleView(PermissionRequiredMixin, View):
    def dispatch(self, *args, **kwargs):
        self.project = get_object_or_404(Project, pk=kwargs.get("pk"))
        self.apikey = get_object_or_404(ApiKey, pk=kwargs.get("apikey_id"))
        self.dataset = get_object_or_404(Dataset, pk=kwargs.get("dataset_id"))
        return super().dispatch(*args, **kwargs)

    def has_permission(self):
        return has_perm(
            self.request.user,
            Action.MANAGE_PROJECT_KEYS,
            self.project,
        )

    def get(self, request, **kwargs):
        scopes = ApiScope.objects.filter(key=self.apikey, dataset=self.dataset)
        scope_list = []
        for sc in scopes:
            if sc.enabled:
                sc.enabled = False
                sc.save()
            else:
                sc.enabled = True
                sc.save()
                scope_list.append(sc.scope)
        existing = ApiScope.objects.filter(key=self.apikey, dataset=self.dataset, enabled=True).values_list(
            "scope", flat=True
        )
        ex_list = list(existing)
        for s in scope_list:
            if s not in ex_list:
                ex_list.append(s)
        headers = {"Content-Type": "application/json; charset=utf-8"}
        data = {"scopes": ex_list}
        error = False
        err_message = ""
        try:
            response = get_auth_session().post(
                SPINTA_SERVER_URL + "/auth/clients" + self.apikey.client_id,
                json=data,
                headers=headers,
            )
        except requests.exceptions.RequestException as e:
            error = True
            err_message = f"Error toggling scopes for apikey with client_id: {self.apikey.client_id}, {e}"
        else:
            if response.status_code != 200:
                error = True
                err_message = f"Error toggling scopes for apikey with client_id: {self.apikey.client_id}"
        if error:
            logger.warning(err_message)
            messages.error(self.request, _("Saugant API raktą įvyko klaida."))
        return redirect(reverse("project-apikeys-detail", args=[self.project.pk, self.apikey.pk]))


class ProjectApiKeysDetailView(LoginRequiredMixin, PermissionRequiredMixin, TemplateView):
    template_name = "vitrina/projects/apikeys_detail.html"
    pk_url_kwarg = "apikey_id"

    object: Project

    def dispatch(self, request, *args, **kwargs):
        self.object = get_object_or_404(Project, pk=kwargs["pk"])
        self.api_key = get_object_or_404(ApiKey, pk=kwargs["apikey_id"])
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(
            self.request.user,
            Action.MANAGE_PROJECT_KEYS,
            self.object,
        )

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("project-list"): _("Panaudojimo atvejai"),
            reverse("project-detail", args=[self.object.pk]): self.object.title,
            reverse("project-permissions", args=[self.object.pk]): _("Leidimai"),
            reverse("project-clients", args=[self.object.pk]): _("Kurti klientą"),
        }

        context_data["project_id"] = self.object.pk
        context_data["project"] = self.object
        api_key = ApiKey.objects.filter(pk=self.api_key.pk).get()
        context_data["key"] = api_key
        scopes = ApiScope.objects.filter(key=api_key)
        grouped = {}
        for scope in scopes:
            grouped.setdefault(scope.dataset, [])
            grouped[scope.dataset].append(scope)
        context_data["scopes"] = grouped
        return context_data


class ProjectApiKeysRegenerateView(PermissionRequiredMixin, UpdateView):
    model = ApiKey
    form_class = ProjectApiKeyRegenerateForm
    template_name = "base_form.html"
    pk_url_kwarg = "apikey_id"

    project: Project

    def dispatch(self, request, *args, **kwargs):
        self.project = get_object_or_404(Project, pk=kwargs["pk"])
        self.apikey = get_object_or_404(ApiKey, pk=kwargs["apikey_id"])
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self):
        return has_perm(
            self.request.user,
            Action.MANAGE_PROJECT_KEYS,
            self.project,
        )

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["project"] = self.project
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["project"] = self.project
        context["can_update_project"] = can_update_project(self.request.user, self.project)
        context["can_view_agreements"] = can_view_agreements(self.request.user, self.project)
        context["parent_links"] = {
            reverse("home"): _("Pradžia"),
            reverse("project-list"): _("Panaudojimo atvejai"),
            reverse("project-detail", args=[self.project.pk]): self.project,
        }
        return context

    def form_valid(self, form):
        self.object = form.save(commit=False)
        self.object.api_key = hash_api_key(form.cleaned_data.get("new_key"))
        headers = {"Content-Type": "application/json; charset=utf-8"}
        data = {"secret": form.cleaned_data.get("new_key")}
        error = False
        err_message = ""
        try:
            response = get_auth_session().post(
                SPINTA_SERVER_URL + "/auth/clients/" + self.apikey.client_name,
                json=data,
                headers=headers,
            )
        except requests.exceptions.RequestException as e:
            error = True
            err_message = f"Error regenerating apikey for apikey with client_name {self.apikey.client_name}, {e}"
        else:
            if response.status_code == 200:
                self.object.save()
            else:
                error = True
                err_message = f"Error regenerating apikey for apikey with client_name {self.apikey.client_name}"
        if error:
            logger.warning(err_message)
            messages.error(self.request, _("Saugant API raktą įvyko klaida."))
        return redirect(reverse("project-permissions", args=[self.project.pk]))


class RemoveDatasetView(LoginRequiredMixin, ProjectViewBaseMixin, PermissionRequiredMixin, DeleteView):
    model = Project
    template_name = "confirm_remove.html"

    def has_permission(self):
        return can_manage_datasets(self.request.user, self.project)

    def form_valid(self, form: BaseForm) -> HttpResponse:
        if self.project.agreements.exists():
            messages.error(
                self.request, _("Negalima pašalinti išteklių iš panaudojimo atvejo, kuris turi sugeneruotų sutarčių.")
            )
            return redirect(reverse("project-detail", args=[self.project.pk]))
        self.project.datasets.remove(self.kwargs.get("dataset_id"))
        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        return reverse("project-datasets", kwargs={"pk": self.project.pk})


class ClientListView(LoginRequiredMixin, ProjectViewBaseMixin, PermissionRequiredMixin, TemplateView):
    template_name = "vitrina/projects/client.html"

    project: Project
    detail_url_name = "project-detail"
    history_url_name = "project-history"

    def has_permission(self) -> bool:
        return can_view_clients(self.request.user, self.project)

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        clients = UseCaseClient.objects.filter(use_case__id=self.project.pk)
        context["can_manage_clients"] = can_manage_clients(self.request.user, self.project)
        context["parent_links"].update(
            {
                None: _("Klientai"),
            }
        )
        context["clients"] = clients
        return context


class ClientCreateView(LoginRequiredMixin, ProjectViewBaseMixin, PermissionRequiredMixin, CreateView):
    model = UseCaseClient
    form_class = ClientCreateForm
    template_name = "base_form.html"

    project: Project

    def has_permission(self) -> bool:
        return can_manage_clients(self.request.user, self.project)

    @transaction.atomic
    def form_valid(self, form) -> HttpResponse:
        self.object: UseCaseClient = form.save(commit=False)
        self.object.user = self.request.user
        self.object.use_case = self.project
        self.object.save()
        active_scopes: dict[str, AgreementScope] = {}
        for agreement_scope in AgreementScope.objects.filter(
            agreement__project_id=self.project.pk, agreement__status=AgreementStatuses.ACTIVE
        ).order_by("resource", "action", "scope"):
            active_scopes.setdefault(agreement_scope.scope, agreement_scope)

        self.object.client_id, secret = OAuthClientManagement.create_oauth_client(
            client_name=self.object.name, scopes=list(active_scopes)
        )
        self.object.save(update_fields=["client_id"])
        for agreement_scope in active_scopes.values():
            UseCaseClientScope.objects.create(
                resource=agreement_scope.resource,
                action=agreement_scope.action,
                scope=agreement_scope.scope,
                use_case_client=self.object,
                is_active=True,
            )

        success_message = _('Klientas "{0}" sukurtas sėkmingai.').format(self.object.name)
        messages.success(self.request, success_message)
        secret_message = _("Kliento raktas - {0}. Butinai išsisaugokite raktą, jis nebebus rodomas!").format(secret)
        messages.error(self.request, secret_message)
        return redirect(reverse("project-clients", args=[self.project.pk]))

    def get_context_data(self, **kwargs) -> dict:
        context_data = super().get_context_data(**kwargs)
        context_data["tabs"] = "vitrina/projects/tabs.html"
        context_data["current_title"] = _("Kliento registracija")
        context_data["parent_links"].update(
            {reverse("project-clients", args=[self.project.pk]): _("Klientai"), None: _("Naujas klientas")}
        )
        return context_data


class ClientUpdateView(LoginRequiredMixin, ProjectViewBaseMixin, PermissionRequiredMixin, UpdateView):
    model = UseCaseClient
    form_class = ClientCreateForm
    template_name = "base_form.html"
    pk_url_kwarg = "client_id"

    project: Project

    def dispatch(self, request, *args, **kwargs) -> HttpResponseBase:
        self.client = get_object_or_404(UseCaseClient, pk=kwargs["client_id"])
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self) -> bool:
        return can_manage_clients(self.request.user, self.project)

    def get_context_data(self, **kwargs) -> dict:
        context_data = super().get_context_data(**kwargs)
        context_data["tabs"] = "vitrina/projects/tabs.html"
        context_data["current_title"] = _("Kliento redagavimas")
        context_data["parent_links"].update(
            {reverse("project-clients", args=[self.project.pk]): _("Klientai"), None: self.client.name}
        )
        return context_data

    @transaction.atomic
    def form_valid(self, form) -> HttpResponse:
        self.object: UseCaseClient = form.save(commit=False)
        self.object.user = self.request.user
        self.object.use_case = self.project
        self.object.save()
        success_message = _('Klientas "{0}" atnaujintas sėkmingai').format(self.object.name)
        messages.success(self.request, success_message)
        return redirect(reverse("project-clients", args=[self.project.pk]))


class ClientDetailView(LoginRequiredMixin, ProjectViewBaseMixin, PermissionRequiredMixin, TemplateView):
    template_name = "vitrina/projects/client_detail.html"
    pk_url_kwarg = "client_id"

    detail_url_name = "project-detail"
    history_url_name = "project-history"

    project: Project

    def dispatch(self, request, *args, **kwargs) -> HttpResponseBase:
        self.client = get_object_or_404(UseCaseClient, pk=kwargs["client_id"])
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self) -> bool:
        return can_view_clients(self.request.user, self.project)

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        scopes = list(UseCaseClientScope.objects.filter(use_case_client__uuid=self.client.uuid))
        context.update(
            {
                "client": self.client,
                "scopes": scopes,
                "can_manage_clients": can_manage_clients(self.request.user, self.project),
            }
        )
        context["parent_links"].update(
            {reverse("project-clients", args=[self.project.pk]): _("Klientai"), None: self.client.name}
        )
        return context


class ClientDeleteView(LoginRequiredMixin, ProjectViewBaseMixin, PermissionRequiredMixin, TemplateView):
    template_name = "confirm_delete.html"

    project: Project

    def dispatch(self, request, *args, **kwargs) -> HttpResponseBase:
        self.client = get_object_or_404(UseCaseClient, pk=kwargs["client_id"], use_case=self.project)
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self) -> bool:
        return can_manage_clients(self.request.user, self.project)

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["object"] = self.client
        context["current_title"] = _("Kliento ištrynimas")
        context["parent_links"].update(
            {
                reverse("project-clients", args=[self.project.pk]): _("Klientai"),
                reverse("project-clients-detail", args=[self.project.pk, self.client.uuid]): self.client.name,
                None: _("Ištrynimas"),
            }
        )
        return context

    def post(self, request, **kwargs) -> HttpResponse:
        name = self.client.name
        try:
            with transaction.atomic():
                if self.client.client_id:
                    OAuthClientManagement.delete_oauth_client(client_id=self.client.client_id)
                self.client.scopes.all().delete()
                self.client.delete()
        except requests.RequestException as e:
            logger.warning(f"Error deleting client with uuid {self.client.uuid}, {e}")
            messages.error(request, _("Ištrinant klientą įvyko klaida."))
            return redirect(reverse("project-clients-detail", args=[self.project.pk, self.client.uuid]))
        messages.success(request, _('Klientas "{0}" ištrintas sėkmingai').format(name))
        return redirect(reverse("project-clients", args=[self.project.pk]))


class ClientScopeCreateView(LoginRequiredMixin, ProjectViewBaseMixin, PermissionRequiredMixin, CreateView):
    model = UseCaseClientScope
    form_class = ClientScopeCreateForm
    template_name = "base_form.html"

    def has_permission(self) -> bool:
        return can_manage_clients(self.request.user, self.project)

    def dispatch(self, request, *args, **kwargs) -> HttpResponseBase:
        self.client = get_object_or_404(UseCaseClient, pk=kwargs["client_id"])

        self.available_scopes = self.get_available_scopes()

        if not self.available_scopes.exists():
            messages.error(request, _("Šiam klientui aktyvių leidimų nėra"))
            return redirect(reverse("project-clients-detail", args=[self.project.pk, self.client.uuid]))

        return super().dispatch(request, *args, **kwargs)

    def get_available_scopes(self):
        use_case_client_scopes = set(
            UseCaseClientScope.objects.filter(use_case_client=self.client).values_list("scope", flat=True)
        )
        return AgreementScope.objects.filter(
            agreement__project_id=self.project.pk, agreement__status=AgreementStatuses.ACTIVE
        ).exclude(scope__in=use_case_client_scopes)

    def get_form_kwargs(self) -> dict:
        kwargs = super().get_form_kwargs()
        kwargs["available_scopes"] = self.available_scopes
        return kwargs

    def form_valid(self, form) -> HttpResponse:
        selected_scope = form.cleaned_data["scope"]

        UseCaseClientScope.objects.create(
            resource=selected_scope.resource,
            action=selected_scope.action,
            scope=selected_scope.scope,
            use_case_client=self.client,
            is_active=False,
        )

        success_message = _('Leidimas "{0}" sukurtas sėkmingai').format(selected_scope.resource)
        messages.success(self.request, success_message)
        return redirect(reverse("project-clients-detail", args=[self.project.pk, self.client.uuid]))

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["tabs"] = "vitrina/projects/tabs.html"
        context.update(
            {
                "client": self.client,
                "current_title": _("Kliento leidimų registracija"),
            }
        )
        context["parent_links"].update(
            {
                reverse("project-clients", args=[self.project.pk]): _("Klientai"),
                reverse("project-clients-detail", args=[self.project.pk, self.client.uuid]): self.client,
                None: _("Naujas leidimas"),
            }
        )
        return context


class ClientScopeToggleView(PermissionRequiredMixin, View):
    template_name = "vitrina/projects/client_detail.html"

    object: Project
    pk_url_kwarg = "client_id"

    project: Project

    def dispatch(self, request, *args, **kwargs) -> HttpResponseBase:
        self.project = get_object_or_404(Project, pk=kwargs["pk"])
        self.client = get_object_or_404(UseCaseClient, pk=kwargs["client_id"])
        self.scope = get_object_or_404(UseCaseClientScope, pk=kwargs["scope_id"])
        return super().dispatch(request, *args, **kwargs)

    def has_permission(self) -> bool:
        return can_manage_clients(self.request.user, self.project)

    @transaction.atomic
    def post(self, request, **kwargs) -> HttpResponse:
        self.scope.is_active = not self.scope.is_active  # Toggle to the opposite status
        OAuthClientManagement.update_oauth_client(
            client_id=self.client.client_id,
            new_scopes=list(self.client.scopes.filter(is_active=True).values_list("scope", flat=True)),
        )
        self.scope.save(update_fields=["is_active", "updated_at"])
        return redirect(reverse("project-clients-detail", args=[self.project.pk, self.client.uuid]))
