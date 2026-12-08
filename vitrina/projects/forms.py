from crispy_forms.helper import FormHelper
from crispy_forms.layout import Layout, Field, Submit, HTML, Div
from django.forms import Form, ModelForm, CharField, ChoiceField, Textarea, ModelChoiceField, BooleanField, RadioSelect

from vitrina.fields import FilerImageField
from vitrina.projects.models import Project, UseCaseClientScope, UseCaseClient
from vitrina.orgs.models import Organization
from vitrina.users.models import User

from django.utils.translation import gettext_lazy as _

from vitrina.smart_contracts.models import AgreementScope


class ProjectForm(ModelForm):
    title = CharField(label=_("Pavadinimas"), help_text=_("Siūlomo panaudojimo atvejo pavadinimas."))
    description = CharField(
        label=_("Aprašymas"),
        widget=Textarea,
        help_text=_("Išsamus pasiūlymo aprašymas."),
    )
    organization = ModelChoiceField(
        Organization.objects.none(),
        label=_("Panaudojimo atvejo iniciatorius"),
        widget=RadioSelect,
        required=False,
        help_text=_(
            "Nurodytos organizacijos vardu, bus galimybė sudaryti duomenų gavimo sutartis, sutartyje nurodant panaudojimo atvejį, kaip duomenų gavimo tikslą.(Atitinka odrl:assignee). Pasirinkus fizinį asmenį, sudaryti sutarčių galimybės nėra. Fizinis asmuo nurodomas tik kaip panaudojimo atvejo autorius."
        ),
    )
    other_assignee_legislations = CharField(
        label=_("Duomenų gavimo teisinis pagrindas"),
        widget=Textarea,
        required=False,
        help_text=_("Duomenų gavėjo pateikiamos nuostatos, kuriomis teisiškai remiamasi norint gauti duomenis."),
    )
    url = CharField(
        label=_("Nuoroda į panaudojimo atvejį"),
        required=False,
        help_text=_("Nuoroda susijusi su siūlomu panaudojimo atveju (github, pagrindinė svetainė, kt.)."),
    )
    image = FilerImageField(
        label=_("Paveiksliukas"),
        required=False,
        upload_to=Project.UPLOAD_TO,
        help_text=_("Paveiksliukas susijęs su pasiūlytu panaudojimo atveju."),
    )
    is_public = BooleanField(
        label=_("Panaudojimo atvejis matomas viešai"),
        required=False,
        help_text=_(
            "Pažymėkite, jeigu norite, kad panaudojimo atvejis būtų matomas viešai visiems. Kitu atveju bus matomas tik gavėjo ir teikėjų organizacijoms."
        ),
    )

    class Meta:
        model = Project
        fields = ["title", "description", "organization", "other_assignee_legislations", "url", "image", "is_public"]

    def __init__(self, *args, **kwargs):
        back_url = kwargs.pop("back_url", "")
        self.user: User = kwargs.pop("user")
        super().__init__(*args, **kwargs)

        project_instance = getattr(self.instance, "pk", None)
        button = _("Išsaugoti") if project_instance else _("Sukurti")

        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "project-form"

        if (
            not project_instance
            and (organization := self.user.viisp_organization)
            and self.user.is_representative_of(organization, True)
        ):
            self.fields["organization"].empty_label = f"{_('Fizinis asmuo')} ({self.user})"
            self.fields["organization"].queryset = Organization.objects.filter(pk=organization.pk)
            self.fields["organization"].label_from_instance = lambda org: _("Organizacija") + f" ({org})"
            self.fields["organization"].initial = organization
        else:
            self.fields.pop("organization", None)

        layout_fields = [
            Field("is_public"),
            Field("title", placeholder=_("Pavadinimas")),
            Field("description", placeholder=_("Aprašymas")),
            Field("other_assignee_legislations", placeholder=_("Teisinis pagrindas")),
            Field("url", placeholder=_("Nuoroda į panaudojimo atvejį")),
            Field("image"),
        ]
        if "organization" in self.fields:
            layout_fields.insert(4, Field("organization"))

        self.helper.layout = Layout(
            *layout_fields,
            Div(
                HTML(f'<a href="{back_url}" class="has-text-info mr-4 mb-1">{_("Atšaukti")}</a>'),
                Submit("submit", button, css_class="button is-primary"),
                css_class="buttons is-right",
            ),
        )


class ProjectReviewForm(Form):
    status = ChoiceField(choices=[(Project.APPROVED, _("Patvirtinti")), (Project.REJECTED, _("Atmesti"))])
    body = CharField(label=_("Komentaras"), widget=Textarea(attrs={"rows": 3}), required=False)

    def __init__(self, project: Project, *args, **kwargs):
        self.project = project
        super().__init__(*args, **kwargs)

    def clean(self):
        status = self.cleaned_data.get("status")
        if status == self.project.status:
            self.add_error("status", _("Dabartinė būsena sutampa su jūsų pateikta"))
        if status == Project.REJECTED and not self.cleaned_data.get("body"):
            self.add_error("body", _("Atmetant panaudojimo atvejį komentaras yra privalomas"))
        return self.cleaned_data


class ClientCreateForm(ModelForm):
    name = CharField(label=_("Pavadinimas"), help_text=_("Kliento pavadinimas"))

    class Meta:
        model = UseCaseClient
        fields = ["name"]

    def __init__(self, *args, **kwargs):
        back_url = kwargs.pop("back_url", "")
        super().__init__(*args, **kwargs)
        project_instance = self.instance if self.instance and self.instance.pk else None
        button = _("Išsaugoti") if project_instance else _("Sukurti")
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "client-form"
        self.helper.layout = Layout(
            Field("name", placeholder=_("Pavadinimas")),
            Div(
                HTML(f'<a href="{back_url}" class="has-text-info mr-4 mb-1">{_("Atšaukti")}</a>'),
                Submit("submit", button, css_class="button is-primary"),
                css_class="buttons is-right",
            ),
        )


class ClientScopeCreateForm(ModelForm):
    scope = ModelChoiceField(
        queryset=AgreementScope.objects.none(),
        label=_("Leidimas"),
        help_text=_("Pasirinkite leidimą"),
    )

    class Meta:
        model = UseCaseClientScope
        fields = ["scope"]

    def __init__(self, *args, available_scopes: UseCaseClientScope = None, **kwargs):
        back_url = kwargs.pop("back_url", "")
        super().__init__(*args, **kwargs)
        self.fields["scope"].queryset = available_scopes
        self.fields["scope"].label_from_instance = lambda obj: str(obj.scope)
        button = _("Pridėti")
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "client-scope-form"
        self.helper.layout = Layout(
            Field("scope", placeholder=_("Leidimai")),
            Div(
                HTML(f'<a href="{back_url}" class="has-text-info mr-4 mb-1">{_("Atšaukti")}</a>'),
                Submit("submit", button, css_class="button is-primary"),
                css_class="buttons is-right",
            ),
        )
