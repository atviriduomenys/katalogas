from datetime import date
from functools import reduce

from crispy_forms.helper import FormHelper
from crispy_forms.layout import Layout, Field, Submit, HTML, Div
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from parler.forms import TranslatableModelForm
from django.forms import (
    BooleanField,
    CharField,
    DateField,
    HiddenInput,
    ModelChoiceField,
    ModelForm,
    CheckboxSelectMultiple,
    ModelMultipleChoiceField,
    RadioSelect,
    Textarea,
)
from django.utils.translation import gettext_lazy as _
from vitrina.search.models import RequestSearchDoc, RequestSearchFacet
from vitrina.search.forms import SearchForm
from vitrina.search.queries import text_query

from vitrina.orgs.models import Organization, Representative
from vitrina.plans.models import Plan, PlanRequest
from vitrina.requests.models import Request
from vitrina.datasets.models import Dataset
from django.utils.html import format_html

from django_select2.forms import ModelSelect2MultipleWidget, Select2MultipleWidget
from vitrina.orgs.forms import OrganizationPlanForm
from vitrina.requests.models import RequestObject
from django.contrib.contenttypes.models import ContentType


class PublisherWidget(ModelSelect2MultipleWidget):
    empty_label = "Pasirinkite organizacijas"
    search_fields = ("title__icontains",)
    is_bound = False

    def build_attrs(self, base_attrs, extra_attrs=None):
        base_attrs = super().build_attrs(base_attrs, extra_attrs)
        base_attrs.update(
            {
                "data-minimum-input-length": 0,
                "data-placeholder": "Organizacijų sąrašas ribojamas, įveskite 3 simbolius,"
                " kad matytumet daugiau rezultatų",
                "style": "min-width: 650px;",
            }
        )
        return base_attrs

    def filter_queryset(self, request, term, queryset=None, **dependent_fields):
        if queryset is None:
            queryset = self.get_queryset()
        search_fields = self.get_search_fields()
        select = Q()
        term = term.replace("\t", " ")
        term = term.replace("\n", " ")
        for t in [t for t in term.split(" ") if not t == ""]:
            select &= reduce(
                lambda x, y: x | Q(**{y: t}),
                search_fields[1:],
                Q(**{search_fields[0]: t}),
            )
        if dependent_fields:
            select &= Q(**dependent_fields)
        if len(term) > 2:
            return queryset.filter(select).distinct().order_by("title")[:10]
        else:
            return queryset.distinct().annotate(dataset_count=Count("dataset")).order_by("-dataset_count")[:10]


class RequestForm(TranslatableModelForm):
    title = CharField(label=_("Pavadinimas"), help_text=_("Trumpas poreikio pavadinimas."))
    description = CharField(
        label=_("Aprašymas"),
        widget=Textarea,
        help_text=_("Išsamus aprašymas - koks yra poreikis."),
    )
    organizations = ModelMultipleChoiceField(
        label=_("Organizacija"),
        queryset=Organization.public.annotate(dataset_count=Count("dataset")).order_by("-dataset_count"),
        required=False,
        help_text=_("Pasirinkimo laukas, organizacija(-os), kurioms poreikio įgyvendinimas/atsakymas yra aktualus."),
        widget=Select2MultipleWidget(),
    )

    class Meta:
        model = Request
        fields = ["title", "description"]

    def __init__(self, *args, **kwargs):
        back_url = kwargs.pop("back_url", "")
        super().__init__(*args, **kwargs)
        request_instance = self.instance if self.instance and self.instance.pk else None
        button = _("Išsaugoti") if request_instance else _("Sukurti")
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "request-form"
        if request_instance:
            self.helper.layout = Layout(
                Field("title", placeholder=_("Pavadinimas")),
                Field("description", placeholder=_("Aprašymas")),
                Div(
                    HTML(f'<a href="{back_url}" class="has-text-info mr-4 mb-1">{_("Atšaukti")}</a>'),
                    Submit("submit", button, css_class="button is-primary"),
                    css_class="buttons is-right",
                ),
            )
        else:
            self.helper.layout = Layout(
                Field("title", placeholder=_("Pavadinimas")),
                Field("description", placeholder=_("Aprašymas")),
                Field("organizations", placeholder=_("Organizacijos")),
                Div(
                    HTML(f'<a href="{back_url}" class="has-text-info mr-4 mb-1">{_("Atšaukti")}</a>'),
                    Submit("submit", button, css_class="button is-primary"),
                    css_class="buttons is-right",
                ),
            )


class RequestEditOrgForm(ModelForm):
    organizations = ModelMultipleChoiceField(
        label="Organizacija",
        widget=PublisherWidget,
        queryset=Organization.objects.filter(),
        to_field_name="pk",
    )
    plural = BooleanField(
        label=_("Pridėti organizaciją ir visas pavaldžias jai organizacijas"),
        required=False,
    )

    class Meta:
        model = Request
        fields = ["organizations"]

    def __init__(self, *args, **kwargs):
        back_url = kwargs.pop("back_url", "")
        super().__init__(*args, **kwargs)
        button = _("Pridėti")
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "request-add-org-form"
        self.initial["organizations"] = []
        self.helper.layout = Layout(
            Field("organizations", placeholder=_("Organizacijos")),
            Field("plural"),
            Div(
                HTML(f'<a href="{back_url}" class="has-text-info mr-4 mb-1">{_("Atšaukti")}</a>'),
                Submit("submit", button, css_class="button is-primary"),
                css_class="buttons is-right",
            ),
        )


class IconChoiceField(ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return format_html(
            '{} <a href="{}" target="_blank"><i class="fas fa-solid fa-chevron-right"></i></a>',
            obj.title,
            obj.get_absolute_url(),
        )


class RequestDatasetsEditForm(ModelForm):
    datasets = IconChoiceField(
        label="Duomenų rinkinys",
        widget=CheckboxSelectMultiple,
        queryset=Dataset.objects.filter(),
        to_field_name="pk",
    )
    dataset_query_limit = 20

    class Meta:
        model = Request
        fields = ["datasets"]

    def __init__(self, *args, **kwargs):
        back_url = kwargs.pop("back_url", "")
        user = kwargs.pop("user", None)
        term = kwargs.pop("term", None)
        super().__init__(*args, **kwargs)
        button = _("Priskirti pažymėtus")
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "request-add-dataset-form"
        self.initial["datasets"] = []
        self.helper.layout = Layout(
            Field("datasets", placeholder=_("Duomenų rinkinys")),
            Div(
                HTML(f'<a href="{back_url}" class="has-text-info mr-4 mb-1">{_("Atšaukti")}</a>'),
                Submit("submit", button, css_class="button is-primary"),
                css_class="buttons is-right",
            ),
        )

        if not user or not user.organization:
            return

        is_open_data_role = Representative.objects.filter(
            user=user,
            content_type=ContentType.objects.get_for_model(Organization),
            object_id=user.organization.pk,
            role__in=Representative.OPEN_DATA_ROLE_KEYS,
        ).exists()

        dataset_filter = Q(organization=user.organization)
        if is_open_data_role:
            dataset_filter &= Q(access_rights__in=(Dataset.PUBLIC, Dataset.RESTRICTED))
        if term:
            dataset_filter &= Q(translations__title__istartswith=term)

        queryset = Dataset.objects.filter(
            pk__in=Dataset.objects.filter(dataset_filter).values_list("pk", flat=True).distinct()
        )

        if not self.data:
            queryset = queryset[: self.dataset_query_limit]

        self.fields["datasets"].queryset = queryset


class RequestSearchForm(SearchForm):
    date_from = DateField(required=False)
    date_to = DateField(required=False)

    facet_model = RequestSearchFacet
    facet_fk = "request_id"

    def filter_by_text(self, queryset, keyword):
        matching = RequestSearchDoc.objects.filter(text_query(keyword)).values("request_id")
        return queryset.filter(pk__in=matching)

    def search(self):
        queryset = super().search()
        if not self.is_valid():
            return queryset
        if self.cleaned_data.get("date_from"):
            queryset = queryset.filter(created__gte=self.cleaned_data["date_from"])
        if self.cleaned_data.get("date_to"):
            queryset = queryset.filter(created__lte=self.cleaned_data["date_to"])
        return queryset


class PlanChoiceField(ModelChoiceField):
    def label_from_instance(self, obj):
        if obj.deadline:
            return format_html('<a href="{}">{} ({})</a>', obj.get_absolute_url(), obj.title, obj.deadline)
        else:
            return format_html('<a href="{}">{}</a>', obj.get_absolute_url(), obj.title)


class RequestIncludePlanForm(ModelForm):
    plan = PlanChoiceField(label=_("Terminas"), widget=RadioSelect(), queryset=Plan.objects.all())
    form_type = CharField(widget=HiddenInput(), initial="include_form")

    class Meta:
        model = PlanRequest
        fields = ("plan",)

    def __init__(self, request, *args, **kwargs):
        back_url = kwargs.pop("back_url", "")
        self.request = request
        super().__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "request-plan-form"
        self.helper.layout = Layout(
            Field("form_type"),
            Field("plan"),
            Div(
                HTML(f'<a href="{back_url}" class="has-text-info mr-4 mb-1">{_("Atšaukti")}</a>'),
                Submit("submit", _("Įtraukti"), css_class="button is-primary"),
                css_class="buttons is-right",
            ),
        )

        self.fields["plan"].queryset = self.fields["plan"].queryset.filter(
            Q(deadline__isnull=True) | Q(deadline__gt=date.today())
        )

    def clean_plan(self):
        plan = self.cleaned_data.get("plan")
        if PlanRequest.objects.filter(plan=plan, request=self.request):
            raise ValidationError(_("Poreikis jau priskirtas šiam planui."))
        return plan


class RequestPlanForm(OrganizationPlanForm):
    form_type = CharField(widget=HiddenInput(), initial="create_form")
    datasets = IconChoiceField(
        queryset=None,
        widget=CheckboxSelectMultiple,
        help_text=_(
            "Jei į planą norite įtraukti ne visus rinkinius, pažymėkite tuos, kuriuos pageidaujate įtraukti. Jei nebus pažymėtas nei vienas rinkinys, tada visi rinkiniai priskirti poreikiui bus įtraukti į planą."
        ),
        required=False,
    )

    class Meta:
        model = Plan
        fields = (
            "title",
            "description",
            "deadline",
            "publisher",
            "provider_title",
            "receiver",
        )

    def __init__(self, obj, organizations, user, *args, **kwargs):
        back_url = kwargs.pop("back_url", "")
        self.obj = obj
        super().__init__(organizations, user, *args, **kwargs)
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "plan-form"
        self.helper.layout = Layout(
            Field("form_type"),
            Field("organizations"),
            Field("user_id"),
            Field("title"),
            Field("description"),
            Field("deadline"),
            Field("receiver"),
            Field("publisher"),
            Field("provider_title"),
            Field("datasets"),
            Div(
                HTML(f'<a href="{back_url}" class="has-text-info mr-4 mb-1">{_("Atšaukti")}</a>'),
                Submit("submit", _("Įtraukti"), css_class="button is-primary"),
                css_class="buttons is-right",
            ),
        )
        request_object_ids = RequestObject.objects.filter(
            content_type=ContentType.objects.get_for_model(Dataset),
            request_id=self.obj.pk,
        ).values_list("object_id", flat=True)
        datasets = Dataset.objects.filter(pk__in=request_object_ids).order_by("-created")
        self.fields["datasets"].queryset = datasets
        if len(self.organizations) == 1:
            self.initial["receiver"] = self.organizations[0]
            self.fields["receiver"].widget = HiddenInput()
        else:
            organization_ids = [org.pk for org in self.organizations]
            self.fields["receiver"].queryset = self.fields["receiver"].queryset.filter(pk__in=organization_ids)

        self.initial["title"] = self.obj.get_plan_title()
