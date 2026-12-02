import datetime

import markdown
from django import forms
from django.db import models
from crispy_forms.helper import FormHelper
from crispy_forms.layout import Layout, Field, Submit, HTML
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.db.models import Case, When, Q, Count
from django.forms.models import ModelChoiceIterator
from django.utils import timezone
from django.utils.functional import lazy
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _, gettext
from django_select2.forms import ModelSelect2MultipleWidget, ModelSelect2Widget
from lark import ParseError

from vitrina.classifiers.models import Status
from vitrina.datasets.structure import Dataset
from vitrina.resources.models import DatasetDistribution
from vitrina.structure import AccessType
from vitrina.structure import spinta as spinta_adapter
from vitrina.structure.element_reads import (
    VISIBILITY_PACKAGE,
    VISIBILITY_PRIVATE,
    VISIBILITY_PROTECTED,
    VISIBILITY_PUBLIC,
    access_level,
    base_element,
    element_child,
    enum_element,
    enum_items,
    header_element,
    implied_of,
    key_search,
    model_elements,
    param_element,
    param_lines,
    prefix_is_known,
    property_elements,
    scope_element,
    visibility_level,
)
from vitrina.structure.helpers import is_time_unit, is_si_unit
from vitrina.structure.release_checks import minimum_number, release_problems
from vitrina.structure.services import (
    check_distribution_name,
    ServiceMemberConflict,
    check_member_conflict,
    enum_uuid,
    param_line_values,
    open_draft_on,
    join_service,
    latest_released_version,
    service_of,
)
from vitrina.structure.semver import InvalidVersionNumber, VersionNumber, parse_version_number
from vitrina.structure.models import (
    EnumItem,
    Metadata,
    Property,
    Model,
    Prefix,
    ServiceMember,
    Version,
    VersionStatus,
    EnumItemElement,
    ModelElement,
    ParamElement,
    PropertyElement,
)
from vitrina.users.models import User


class ModelChoiceTypeField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        if obj.description:
            return format_html('{}<br/><p class="help">{}</p>', obj.name, obj.description)
        else:
            return obj.name


def _get_level_title(title: str, description: str | None = None) -> str:
    def _render() -> str:
        title_text = gettext(title)
        if description:
            description_text = gettext(description)
            return mark_safe(f'{title_text}<br/><p class="help">{description_text}</p>')
        return title_text

    return lazy(_render, str)()


def _get_visibility(visibility: int) -> str:
    if visibility == VISIBILITY_PRIVATE:
        return "private"
    elif visibility == VISIBILITY_PROTECTED:
        return "protected"
    elif visibility == VISIBILITY_PACKAGE:
        return "package"
    elif visibility == VISIBILITY_PUBLIC:
        return "public"
    return ""


VISIBILITY_LEVEL_CHOICES = (
    (None, _get_level_title(_("Nepasirinkta"))),
    (
        0,
        _get_level_title(
            _("Metaduomenys nepublikuojami (private)"),
        ),
    ),
    (
        1,
        _get_level_title(
            _("Naudojamas informacinės sistemos (IS) lygmeniu (protected)"),
            _(
                "Nėra jokios Informacinės sistemos, kurioje tvarkomi duomenys arba Informacinė sistema nėra registruota Kataloge"
            ),
        ),
    ),
    (
        2,
        _get_level_title(
            _("Naudojamas LT lygmeniu (package)"),
            _("Įteisintas Informacinės sistemos nuostatuose ir kituose LT teisės aktuose"),
        ),
    ),
    (
        3,
        _get_level_title(
            _("Naudojamas EU lygmeniu (public)"),
        ),
    ),
)


def _set_placeholder(field: forms.Field, implied) -> None:
    """Shows an implied value as the placeholder of a field, never as its value (spec 5.9)."""
    if isinstance(field, forms.ModelChoiceField):
        field.empty_label = str(implied)
    elif isinstance(field, forms.ChoiceField):
        label = next((text for value, text in field.choices if str(value) == str(implied)), str(implied))
        field.choices = [("", label), *(c for c in field.choices if c[0] not in ("", None, "None"))]
    else:
        field.widget.attrs["placeholder"] = str(implied)


def _is_empty(value) -> bool:
    return value in (None, "", "None")


def _check_uri(uri: str, version: Version) -> None:
    """A uri with a prefix must name a known prefix: a global one or one of `version` (spec 6.2)."""
    if "://" not in uri and ":" not in uri:
        raise ValidationError(_(f'Nevalidus uri "{uri}" formatas.'))
    if "://" not in uri and ":" in uri:
        parts = uri.split(":")
        if len(parts) != 2:
            raise ValidationError(_(f'Nevalidus uri "{uri}" formatas.'))
        prefix = parts[0]
        known = Prefix.objects.filter(content_type=None, object_id=None, name=prefix).exists()
        if not known and not prefix_is_known(version, prefix):
            raise ValidationError(_(f'Neatpažintas "{prefix}" prefiksas.'))


class EnumNameForm(forms.Form):
    """The name of a named enum list (spec 6.9, D-011). The name is its key, so it must not be another list's."""

    name = forms.CharField(label=_("Reikšmių sąrašo pavadinimas"), max_length=400)

    def __init__(self, version: Version, current: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.version = version
        self.current = current
        self.helper = FormHelper()
        self.helper.form_id = "enum-name-form"
        self.helper.layout = Layout(Field("name"), Submit("submit", _("Redaguoti"), css_class="button is-primary"))

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if not name or "/" in name:
            raise ValidationError(_("Pavadinimas turi būti netuščias ir be „/“ ženklo."))
        if name != self.current and enum_element(self.version, name) is not None:
            raise ValidationError(_("Reikšmių sąrašas tokiu pavadinimu jau yra."))
        return name


class EnumForm(forms.ModelForm):
    value = forms.CharField(label=_("Reikšmė"), help_text=_("Fiksuotos reikšmės vertė."), required=False)
    source = forms.CharField(
        label=_("Reikšmė šaltinyje"),
        required=False,
        help_text=_("Fiksuotos reikšmės vertė šaltinyje."),
    )
    access = forms.ChoiceField(
        label=_("Prieigos lygmuo"),
        choices=AccessType.choices,
        required=False,
        help_text=_("Prieigos lygis, naudojamas pagal nutylėjimą visiems šios vardų erdvės elementams."),
    )
    status = ModelChoiceTypeField(
        label=_("Būsena"),
        required=False,
        queryset=(
            Status.objects.exclude(Q(codename__in=["develop", "completed"]) | Q(codename__isnull=True)).order_by("id")
        ),
        widget=forms.RadioSelect,
        help_text=_("Savybė nurodanti modelio metaduomenų gyvavimo ciklo būseną."),
    )
    visibility = forms.ChoiceField(
        label=_("Metaduomenų matomumas"),
        required=False,
        widget=forms.RadioSelect,
        choices=VISIBILITY_LEVEL_CHOICES,
        help_text=_("Savybė nurodanti modelio laukų metaduomenų matomumo ir prieinamumo lygį. "),
    )
    eli = forms.URLField(
        label=_("Europos teisės akto identifikatorius (ELI)"),
        required=False,
        help_text=_(
            "Teisės akto identifikavimo standartas, leidžiantis nurodyti ne tik patį teisės akto dokumentą, bet ir konkrečią vietą dokumente. <br> "
            """Pateikti konkrečią vietą teisės akto dokumente: po # pateikite konkrečią vietą: "#17.2" <br>"""
            "Tais atvejais, kai yra keli dokumentai su priedais: "
            """ "#priedas1/17.2" """
            """ "17.2/17.2.5", """
            """kur "priedas1" yra dokumento failo pavadinimas."""
        ),
    )
    title = forms.CharField(
        label=_("Pavadinimas"),
        required=False,
        help_text=_("Duomenų rinkinio ar vardų erdvės pavadinimas."),
    )
    description = forms.CharField(
        label=_("Aprašymas"),
        widget=forms.Textarea(attrs={"rows": 8}),
        required=False,
        help_text=_("Duomenų rinkinio ar vardų erdvės aprašymas."),
    )

    class Meta:
        model = EnumItem
        fields = (
            "value",
            "source",
            "access",
            "status",
            "visibility",
            "eli",
            "title",
            "description",
        )

    def __init__(
        self,
        user: User | AnonymousUser,
        version: Version,
        prop_uuid: str,
        *args,
        item_uuid: str | None = None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        instance = self.instance if self.instance and self.instance.pk else None
        self.user = user
        self.version = version
        self.prop_uuid = prop_uuid
        self.item_uuid = item_uuid
        self.list_uuid = enum_uuid(prop_uuid, "")
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "enum-form"
        self.helper.layout = Layout(
            Field("value"),
            Field("source"),
            Field("access"),
            Field("status"),
            Field("visibility"),
            Field("eli"),
            Field("title"),
            Field("description"),
            Submit(
                "submit",
                _("Redaguoti") if instance else _("Sukurti"),
                css_class="button is-primary",
            ),
        )

        self.fields["access"].choices = [("", ""), *AccessType.choices]
        item = element_child(version, EnumItemElement, item_uuid) if item_uuid else None
        implied = implied_of(version, item_uuid) if item is not None else {}
        given = {}
        if item is not None:
            given = {
                "value": item.prepare,
                "source": item.source,
                "access": access_level(item.access),
                "title": item.safe_translation_getter("title", any_language=False) or "",
                "description": item.safe_translation_getter("description", any_language=False) or "",
                "visibility": visibility_level(item.visibility),
                "eli": item.eli,
                "status": Status.objects.filter(codename=item.status).first() if item.status else None,
            }
        self.initial.update(given)
        if self.initial.get("visibility") is None:
            self.initial["visibility"] = "None"

        is_open_data_representative = self.user and (self.user.is_open_data_representative_for(version.dataset))

        if is_open_data_representative:
            self.fields["visibility"].choices = [
                (None, _get_level_title(_("Nepasirinkta"))),
                (2, _get_level_title(_("Naudojamas LT lygmeniu (package)"))),
                (3, _get_level_title(_("Naudojamas EU lygmeniu (public)"))),
            ]
            current_visibility = self.initial.get("visibility")
            if current_visibility == "None":
                current_visibility = None
            allowed_visibility_values = [choice[0] for choice in self.fields["visibility"].choices]
            if current_visibility not in allowed_visibility_values:
                self.initial["visibility"] = "None"

        for name, value in given.items():
            if value in (None, "") and implied.get(name) not in (None, ""):
                _set_placeholder(self.fields[name], implied[name])

    def _is_value_not_unique(self, value: tuple[str, str], exclude_item_uuid: str | None = None) -> bool:
        for item in enum_items(self.version, self.list_uuid):
            if item.uuid != exclude_item_uuid and (item.source, item.prepare) == value:
                return True
        return False

    def clean_value(self):
        if not (value := self.cleaned_data.get("value")):
            return value

        try:
            spinta_adapter.parse_expression(value)
        except ParseError as e:
            raise ValidationError(e)

        return value

    def clean_description(self):
        description = self.cleaned_data.get("description")
        if description:
            md = markdown.Markdown()
            try:
                md.convert(description)
            except Exception:
                raise ValidationError(_("Aprašymas neatitinka Markdown formato."))
        return description

    def clean_visibility(self):
        visibility = self.cleaned_data.get("visibility")
        if visibility in ("None", "", None):
            return None
        visibility = int(visibility)
        visibility_str = _get_visibility(visibility)

        if prop := element_child(self.version, PropertyElement, self.prop_uuid):
            if (property_visibility := visibility_level(prop.visibility)) is None:
                model = element_child(self.version, ModelElement, prop.model_uuid)
                model_visibility = visibility_level(model.visibility) if model else None
                if model_visibility is not None and visibility > model_visibility:
                    model_visibility_str = _get_visibility(model_visibility)
                    raise ValidationError(
                        _(
                            "Metaduomenų matomumas '{0}' negali būti didesnis nei duomenų modelio matomumas '{1}'."
                        ).format(visibility_str, model_visibility_str)
                    )
            elif visibility > property_visibility:
                property_visibility_str = _get_visibility(property_visibility)
                raise ValidationError(
                    _("Metaduomenų matomumas '{0}' negali būti didesnis nei duomenų lauko matomumas '{1}'.").format(
                        visibility_str, property_visibility_str
                    )
                )

        return visibility

    def clean(self) -> dict:
        cleaned_data = super().clean()

        if self.errors:
            return cleaned_data

        source = cleaned_data.get("source")
        prepare = cleaned_data.get("value")

        if self._is_value_not_unique((source, prepare), exclude_item_uuid=self.item_uuid):
            error_msg = _(
                'Galima reikšmė "{prepare}" su reikšme šaltinyje "{source}" jau egzistuoja.'.format(
                    prepare=prepare, source=source
                )
            )
            self.add_error("value", error_msg)

        return cleaned_data


MODEL_LEVEL_CHOICES = (
    (None, _get_level_title(_("Nenurodyta"))),
    (
        0,
        _get_level_title(
            _("Nėra identifikatoriaus"),
            _("Duomenyse nėra tokio duomenų lauko, kuris unikaliai identifikuoja objektą."),
        ),
    ),
    (
        1,
        _get_level_title(
            _("Neunikalus identifikatorius"),
            _(
                "Duomenų laukas parinktas kaip identifikatorius nėra unikalus arba parinktas "
                "laukas nėra privalomas ir ne visi objektai gali turėti reikšmę."
            ),
        ),
    ),
    (
        2,
        _get_level_title(
            _("Nepatikimas identifikatorius"),
            _("Duomenų lauko, kuris yra parinktas kaip identifikatorius, reikšmės gali keistis."),
        ),
    ),
    (
        3,
        _get_level_title(
            _("Patikimas identifikatorius"),
            _(
                "Naudojamas patikimas lokalus identifikatorius, tačiau objektams nėra priskirtas "
                "globalus nekintantis identifikatorius."
            ),
        ),
    ),
    (
        4,
        _get_level_title(
            _("Globalus identifikatorius"),
            _("Objektams priskirtas globalus nekintantis identifikatorius."),
        ),
    ),
)

BASE_LEVEL_CHOICES = (
    (None, _get_level_title(_("Nenurodyta"))),
    (
        0,
        _get_level_title(
            _("Nėra per ką sieti"),
            _("Nėra tokių duomenų laukų, per kuriuos būtų galima daryti susiejimą."),
        ),
    ),
    (
        1,
        _get_level_title(
            _("Susiejimas neįmanomas"),
            _(
                "Modelio ir jo bazės susiejimas nėra įmanomas, kadangi laukai, per kuriuos "
                "siejama turi skirtingos formos reikšmes, nors semantiškai laukai, per kuriuos "
                "galimas susiejimas turi tą pačią prasmę."
            ),
        ),
    ),
    (
        2,
        _get_level_title(
            _("Susiejimas nepatikimas"),
            _(
                "Modelio ir jo bazės susiejimas galimas per duomenų laukus, kurie nėra objekto "
                "identifikatoriai ir gali keistis, pavyzdžiui siejimas pagal pavadinimą ar aprašymą. "
                "Daugelis objektų, gali būti susieti, nes tarkim pavadinimai sutampa, bet gali būti "
                "tokių atvejų, kur pavadinimai nesutampa."
            ),
        ),
    ),
    (
        3,
        _get_level_title(
            _("Susiejimas netikrinant"),
            _(
                "Modelio ir jo bazės susiejimas daromas per patikimą identifikatorių, tačiau nėra "
                "daromas patikrinimas ar duomenys tikrai susisieja."
            ),
        ),
    ),
    (
        4,
        _get_level_title(
            _("Susiejimas tikrinant"),
            _(
                "Modelio ir jo bazės siejimas atliekamas ne tik naudojant patikimą identifikatorių, "
                "tačiau teikiant duomenis užtikrinamas identifikatorių vientisumas."
            ),
        ),
    ),
)


class OrderedModelMultipleChoiceField(forms.ModelMultipleChoiceField):
    def clean(self, value):
        qs = super(OrderedModelMultipleChoiceField, self).clean(value)
        preserved = Case(*[When(pk=pk, then=pos) for pos, pk in enumerate(value)])
        return qs.filter(pk__in=value).order_by(preserved)


class OrderMixin:
    def optgroups(self, name, value, attrs=None):
        default = (None, [], 0)
        groups = [default]
        has_selected = False
        selected_choices = {str(v) for v in value}
        if not self.is_required and not self.allow_multiple_selected:
            default[1].append(self.create_option(name, "", "", False, 0))
        if not isinstance(self.choices, ModelChoiceIterator):
            return super().optgroups(name, value, attrs=attrs)
        selected_choices = {c for c in selected_choices if c not in self.choices.field.empty_values}
        field_name = self.choices.field.to_field_name or "pk"

        preserved = Case(*[When(pk=pk, then=pos) for pos, pk in enumerate(value)])
        query = Q(**{"%s__in" % field_name: selected_choices})
        for obj in self.choices.queryset.filter(query).order_by(preserved):
            option_value = self.choices.choice(obj)[0]
            option_label = self.label_from_instance(obj)

            selected = str(option_value) in value and (has_selected is False or self.allow_multiple_selected)
            if selected is True and has_selected is False:
                has_selected = True
            index = len(default[1])
            subgroup = default[1]
            subgroup.append(self.create_option(name, option_value, option_label, selected_choices, index))
        return groups


class ElementSearchMixin:
    """The search of a choice widget: the name and the title of each choice's element row (D-065), not its `Metadata` row."""

    element_type: type[models.Model]

    def get_search_fields(self):
        return []

    def filter_queryset(self, request, term, queryset=None, **dependent_fields):
        if queryset is None:
            queryset = self.get_queryset()
        queryset = super().filter_queryset(request, "", queryset, **dependent_fields)
        return key_search(queryset, term or "", self.element_type)


class RefWidget(ElementSearchMixin, OrderMixin, ModelSelect2MultipleWidget):
    model = Property
    element_type = PropertyElement
    dependent_fields = {"model_id": "model__pk"}


class BaseWidget(ElementSearchMixin, ModelSelect2Widget):
    model = Model
    element_type = ModelElement

    def label_from_instance(self, obj):
        if obj.title:
            return f"{obj.name} - {obj.title}"
        else:
            return obj.name


class BaseRefWidget(ElementSearchMixin, OrderMixin, ModelSelect2MultipleWidget):
    model = Property
    element_type = PropertyElement
    dependent_fields = {"base": "model"}


class RefPropsWidget(ElementSearchMixin, OrderMixin, ModelSelect2MultipleWidget):
    model = Property
    element_type = PropertyElement
    dependent_fields = {"ref": "model"}


def _check_prepare_ast(ast, model_props, bind=False):
    if isinstance(ast, dict):
        if ast.get("name") == "bind":
            bind = True
        for arg in ast.get("args", []):
            _check_prepare_ast(arg, model_props, bind)
    elif bind:
        if ast not in model_props:
            raise ValidationError(_(f'Duomenų filtre nurodytas modelyje neegzistuojantis laukas: "{ast}".'))


class ModelCreateForm(forms.ModelForm):
    name = forms.CharField(
        label=_("Kodinis pavadinimas"),
        help_text=_("Savybė nurodanti duomenų lauko pavadinimą, modelio atributas."),
    )
    source = forms.CharField(
        label=_("Duomenų šaltinis"),
        required=False,
        help_text=_("Duomenų lauko pavadinimas šaltinyje. Prasmė priklauso nuo resource.type."),
    )
    prepare = forms.CharField(
        label=_("Duomenų filtras"),
        required=False,
        help_text=_("Formulė skirta duomenų tikrinimui ir transformavimui arba statinės reikšmės pateikimui."),
    )
    uri = forms.CharField(
        label=_("Klasė"),
        required=False,
        help_text=_("Sąsaja su išoriniu žodynu."),
    )
    level = forms.ChoiceField(
        label=_("Brandos lygis"),
        required=False,
        widget=forms.RadioSelect,
        choices=MODEL_LEVEL_CHOICES,
        help_text=_(
            "Modelio brandos lygis, nusakantis modelio brandos lygį, pavyzdžiui ar nurodytas pirminis raktas, "
            "ar modelio pavadinimas atitinka kodiniams pavadinimams keliamus reikalavimus."
        ),
    )
    status = ModelChoiceTypeField(
        label=_("Būsena"),
        required=False,
        queryset=(
            Status.objects.exclude(Q(codename__in=["develop", "completed"]) | Q(codename__isnull=True)).order_by("id")
        ),
        widget=forms.RadioSelect,
        help_text=_("Savybė nurodanti modelio metaduomenų gyvavimo ciklo būseną."),
    )
    distribution = forms.ModelChoiceField(
        label=_("Pateiktis"),
        required=False,
        queryset=DatasetDistribution.objects.none(),
        help_text=_("Savybė nurodanti modelio pateiktį."),
    )
    visibility = forms.ChoiceField(
        label=_("Metaduomenų matomumas"),
        required=False,
        widget=forms.RadioSelect,
        choices=VISIBILITY_LEVEL_CHOICES,
        help_text=_("Savybė nurodanti modelio laukų metaduomenų matomumo ir prieinamumo lygį."),
    )
    eli = forms.URLField(
        label=_("Europos teisės akto identifikatorius (ELI)"),
        required=False,
        help_text=_(
            "Teisės akto identifikavimo standartas, leidžiantis nurodyti ne tik patį teisės akto dokumentą, bet ir konkrečią vietą dokumente. <br> "
            """Pateikti konkrečią vietą teisės akto dokumente: po # pateikite konkrečią vietą: "#17.2" <br>"""
            "Tais atvejais, kai yra keli dokumentai su priedais: "
            """ "#priedas1/17.2" """
            """ "17.2/17.2.5", """
            """kur "priedas1" yra dokumento failo pavadinimas."""
        ),
    )
    title = forms.CharField(
        label=_("Pavadinimas"),
        required=False,
        help_text=_(
            "Trumpas modelio pavadinimas. Pirmas žodis iš didžiosios raidės, pavadinimo gale taško nereikia. "
            "Pavadinime nereikia kartoti duomenų rinkinio pavadinimo. "
            "Modelio pavadinimas rašomas duomenų rinkinio kontekste."
        ),
    )
    description = forms.CharField(
        label=_("Aprašymas"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 8}),
        help_text=_("Modelio aprašymas."),
    )

    base = forms.ModelChoiceField(
        label=_("Modelio bazė"),
        required=False,
        queryset=Model.objects.all(),
        widget=BaseWidget(attrs={"data-width": "100%", "data-minimum-input-length": 0}),
        help_text=_(
            "Modelio bazė naudojama objekto identifikatoriams susieti, "
            "kai keli skirtingi duomenų modeliai aprašo tą pačią realaus pasaulio esybę."
        ),
    )
    base_ref = OrderedModelMultipleChoiceField(
        label=_("Pirminis raktas"),
        required=False,
        widget=BaseRefWidget(attrs={"data-width": "100%", "data-minimum-input-length": 0}),
        queryset=Property.objects.all(),
        help_text=_(
            "model.property reikšmė, kurios pagalba model objektai siejami su base objektais. "
            "Jei susiejimas pagal vieną model.property yra neįmanomas, galima nurodyti kelis model.property pavadinimus, "
            "atskirtus kableliu. Galima naudoti tik tuos model.property, kurie neturi nurodyto property.type, "
            "kas reiškia, kad toks pat laukas turi būti tiek base, tiek model laukų sąraše."
        ),
    )
    base_level = forms.ChoiceField(
        label=_("Brandos lygis"),
        required=False,
        widget=forms.RadioSelect,
        choices=BASE_LEVEL_CHOICES,
        help_text=_(
            "Brandos lygis, nurodantis modelio susiejamumą su nurodytu baziniu modeliu. "
            "Plačiau žiūrėti Ryšiai tarp modelių | Brandos lygis. Jei brandos lygis yra žemesnis nei 3, "
            "tada identifikatorių siejimas nėra atliekamas, "
            "tokiu būdu tiesiog nurodomas semantinis susiejimas metaduomenų, o ne duomenų lygmenyje."
        ),
    )

    comment = forms.CharField(
        label=_("Keitimo komentaras"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 6}),
        help_text=_(
            "Pateikiamas komentaras apie šio modelio pakeitimus ar jų priežastis. "
            "Naudinga versijavimui ir bendradarbiavimui."
        ),
    )
    is_parameterized = forms.BooleanField(
        label=_("Parametrizuotas"),
        required=False,
        help_text=_("Žymė, nurodanti ar modelis yra parametrizuotas - t.y. turi dinamiškai kintančių dalių ar filtrų."),
    )

    class Meta:
        model = Metadata
        fields = (
            "name",
            "source",
            "prepare",
            "uri",
            "level",
            "status",
            "visibility",
            "eli",
            "title",
            "description",
            "base",
            "base_ref",
            "base_level",
            "comment",
            "is_parameterized",
        )

    def __init__(
        self,
        user: User | AnonymousUser,
        dataset: Dataset,
        metadata_version: Version,
        *args,
        model_uuid: str | None = None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.user = user
        self.dataset = dataset
        self.metadata_version = metadata_version
        self.model_uuid = model_uuid
        self.model_row = element_child(metadata_version, ModelElement, model_uuid) if model_uuid else None
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "model-form"
        self.helper.layout = Layout(
            Field("name"),
            Field("source"),
            Field("prepare"),
            Field("uri"),
            Field("level"),
            Field("status"),
            Field("visibility"),
            Field("eli"),
            Field("title"),
            Field("distribution"),
            Field("description"),
            Field("is_parameterized"),
            HTML(f'<hr><h4 class="custom-title mt-5">{_("Modelio bazė")}</h4>'),
            Field("base"),
            Field("base_ref"),
            Field("base_level"),
            HTML(f'<hr><h4 class="custom-title mt-5">{_("Istorija")}</h4>'),
            Field("comment"),
            Submit("submit", _("Sukurti"), css_class="button is-primary"),
        )
        self.fields["distribution"].queryset = (
            DatasetDistribution.objects.exclude(format__extension="UAPI")
            .filter(dataset=dataset)
            .filter(Q(metadata_version=self.metadata_version) | Q(metadata_version__isnull=True))
        )
        self.initial["level"] = "None"
        self.initial["base_level"] = "None"
        self.initial["visibility"] = "None"

        is_open_data_representative = self.user and (self.user.is_open_data_representative_for(dataset))

        if is_open_data_representative:
            self.fields["visibility"].choices = [
                (None, _get_level_title(_("Nepasirinkta"))),
                (2, _get_level_title(_("Naudojamas LT lygmeniu (package)"))),
                (3, _get_level_title(_("Naudojamas EU lygmeniu (public)"))),
            ]

    def clean_level(self):
        level = self.cleaned_data.get("level")
        if level and level != "None":
            return int(level)
        return None

    def clean_base_level(self):
        level = self.cleaned_data.get("base_level")
        if level and level != "None":
            return int(level)
        return None

    def clean_distribution(self):
        distribution = self.cleaned_data.get("distribution")
        if distribution is not None:
            check_distribution_name(self.metadata_version, distribution.name or "", distribution.element_uuid)
        return distribution

    def clean_prepare(self):
        prepare = self.cleaned_data.get("prepare")
        props = (
            property_elements(self.metadata_version, self.model_uuid).values_list("name", flat=True)
            if self.model_uuid
            else []
        )
        if prepare:
            try:
                prepare_ast = spinta_adapter.parse_expression(prepare)
            except ParseError as e:
                raise ValidationError(e)
            _check_prepare_ast(prepare_ast, props)
        return prepare

    def clean_name(self):
        name = self.cleaned_data.get("name")
        header = header_element(self.metadata_version)
        metadata_name = f"{header.name}/{name}" if header and header.name else name

        taken = model_elements(self.metadata_version).filter(name=metadata_name)
        if self.model_uuid:
            taken = taken.exclude(uuid=self.model_uuid)

        if name:
            if not name[0].isupper():
                raise ValidationError(_("Pirmas kodinio pavadinimo simbolis turi būti didžioji raidė."))
            elif any(not c.isalnum() for c in name):
                raise ValidationError(
                    _("Pavadinime gali būti didžiosos/mažosios raidės ir skaičiai, jokie kiti simboliai negalimi.")
                )
            elif not name.isascii():
                raise ValidationError(_("Kodiniame pavadinime gali būti naudojamos tik lotyniškos raidės."))
            elif taken.exists():
                raise ValidationError(_("Modelis su tokiu kodiniu pavadinimu jau egzistuoja."))
        return name

    def clean_uri(self):
        uri = self.cleaned_data.get("uri")
        if uri:
            _check_uri(uri, self.metadata_version)
        return uri

    def clean_description(self):
        description = self.cleaned_data.get("description")
        if description:
            md = markdown.Markdown()
            try:
                md.convert(description)
            except Exception:
                raise ValidationError(_("Aprašymas neatitinka Markdown formato."))
        return description

    def clean_visibility(self):
        visibility = self.cleaned_data.get("visibility")
        uri = self.cleaned_data.get("uri")

        if visibility == "None":
            return None

        visibility = int(visibility)

        if visibility == VISIBILITY_PUBLIC and not uri:
            raise ValidationError(_("Stulpelis 'Klasė' turi būti užpildytas pasirenkant šį metaduomenų matomumo lygį."))

        return visibility


class ModelUpdateForm(ModelCreateForm):
    ref = OrderedModelMultipleChoiceField(
        label=_("Pirminis raktas"),
        required=False,
        widget=RefWidget(attrs={"data-width": "100%", "data-minimum-input-length": 0}),
        queryset=Property.objects.all(),
    )

    class Meta:
        model = Metadata
        fields = (
            "name",
            "ref",
            "source",
            "prepare",
            "uri",
            "is_parameterized",
            "level",
            "status",
            "distribution",
            "visibility",
            "eli",
            "title",
            "description",
            "base",
            "base_ref",
            "base_level",
            "comment",
        )

    def __init__(self, user: User | AnonymousUser, dataset: Dataset, metadata_version: Version, *args, **kwargs):
        super().__init__(user, dataset, metadata_version, *args, **kwargs)
        instance = self.instance if self.instance and self.instance.pk else None
        self.user = user
        self.helper.layout = Layout(
            Field("name"),
            Field("ref"),
            Field("source"),
            Field("prepare"),
            Field("uri"),
            Field("level"),
            Field("status"),
            Field("visibility"),
            Field("eli"),
            Field("title"),
            Field("distribution"),
            Field("description"),
            Field("is_parameterized"),
            HTML(f'<hr><h4 class="custom-title mt-5">{_("Modelio bazė")}</h4>'),
            Field("base"),
            Field("base_ref"),
            Field("base_level"),
            HTML(f'<hr><h4 class="custom-title mt-5">{_("Istorija")}</h4>'),
            Field("comment"),
            Submit("submit", _("Redaguoti"), css_class="button is-primary"),
        )

        row = self.model_row
        if row is not None:
            default_status = Status.objects.filter(is_default=True).first()
            level = row.level_given
            visibility = visibility_level(row.visibility)
            given = {
                "name": row.name.split("/")[-1],
                "source": row.source,
                "prepare": row.prepare,
                "uri": row.uri,
                "level": level if level is not None else "None",
                "visibility": visibility if visibility is not None else "None",
                "status": Status.objects.filter(codename=row.status).first() or default_status,
                "eli": row.eli,
                "title": row.safe_translation_getter("title", any_language=False) or "",
                "description": row.safe_translation_getter("description", any_language=False) or "",
            }
            self.initial.update(given)
            implied = implied_of(self.metadata_version, self.model_uuid)
            for name, value in given.items():
                if _is_empty(value) and not _is_empty(implied.get(name)):
                    _set_placeholder(self.fields[name], implied[name])
            base = base_element(self.metadata_version, self.model_uuid)
            if base is not None:
                self.initial["base_level"] = base.level_given if base.level_given is not None else "None"

        # Deferred to 35-1-10: the key lists, the flags and the distribution have no element column (spec 6.9).
        model = instance.object if instance else None
        if model is not None:
            self.initial["ref"] = model.property_list.order_by("order").values_list("property", flat=True)
            self.initial["is_parameterized"] = model.is_parameterized
            self.initial["distribution"] = model.distribution_id
            if model.base:
                self.initial["base"] = model.base.model
                self.initial["base_ref"] = model.base.property_list.order_by("order").values_list("property", flat=True)


PROPERTY_LEVEL_CHOICES = (
    (None, _get_level_title(_("Nenurodyta"))),
    (
        0,
        _get_level_title(_("Duomenų nėra"), _("Tokių duomenų nėra, tačiau jie yra reikalingi.")),
    ),
    (
        1,
        _get_level_title(
            _("Laisvos formos duomenys"),
            _(
                "Duomenys pateikti nesilaikant vientisumo ar aiškios struktūros, dažnai tai "
                "yra laisvos formos tekstas arba duomenys įvedami ranka."
            ),
        ),
    ),
    (
        2,
        _get_level_title(
            _("Nestandartiniai duomenys"),
            _("Duomenyse išlaikytas vientisumas ir aiški struktūra, tačiau duomenys pateikti nestandartine forma."),
        ),
    ),
    (
        3,
        _get_level_title(
            _("Standartinė forma"),
            _("Duomenys pateikti standartine forma, tačiau nėra nurodyti vienetai ar duomenų tikslumas."),
        ),
    ),
    (
        4,
        _get_level_title(
            _("Identifikatoriai"),
            _("Duomenys susieti su kitais duomenimis, vienetais, klasifikatoriais, nurodytas duomenų tikslumas."),
        ),
    ),
    (
        5,
        _get_level_title(
            _("Standartai"),
            _("Duomenys susieti su standartiniais žodynais/ontologijomis."),
        ),
    ),
)


class PropertyRefWidget(ElementSearchMixin, ModelSelect2Widget):
    model = Model
    element_type = ModelElement
    dependent_fields = {"dataset_id": "dataset__pk"}

    def label_from_instance(self, obj):
        if obj.title:
            return f"{obj.name} - {obj.title}"
        else:
            return obj.name

    def filter_queryset(self, request, term, queryset=None, **dependent_fields):
        dataset_id = None
        if "dataset__pk" in dependent_fields:
            dataset_id = dependent_fields.pop("dataset__pk")
        queryset = super().filter_queryset(request, term, queryset, **dependent_fields)

        top_models = (
            queryset.annotate(count=Count("ref_model_properties")).order_by("-count")[:5].values_list("pk", flat=True)
        )
        dataset_models = []
        if dataset_id:
            dataset_models = (
                queryset.filter(dataset__pk=dataset_id).exclude(pk__in=top_models).values_list("pk", flat=True)
            )
        if top_models or dataset_models:
            ids = []
            ids.extend(top_models)
            ids.extend(dataset_models)
            preserved = Case(*[When(pk=pk, then=pos) for pos, pk in enumerate(ids)])

            if term:
                queryset = queryset.order_by(preserved)
            else:
                queryset = queryset.filter(pk__in=ids).order_by(preserved)
        return queryset


TYPES = (
    ("any", _("any")),
    ("pk", _("pk")),
    ("date", _("date")),
    ("time", _("time")),
    ("datetime", _("datetime")),
    ("temporal", _("temporal")),
    ("string", _("string")),
    ("binary", _("binary")),
    ("integer", _("integer")),
    ("number", _("number")),
    ("boolean", _("boolean")),
    ("url", _("url")),
    ("uri", _("uri")),
    ("image", _("image")),
    ("geometry", _("geometry")),
    ("spatial", _("spatial")),
    ("ref", _("ref")),
    ("backref", _("backref")),
    ("generic", _("generic")),
    ("object", _("object")),
    ("file", _("file")),
    ("rql", _("rql")),
    ("json", _("json")),
    ("denorm", _("denorm")),
    ("inherit", _("inherit")),
)


class PropertyForm(forms.ModelForm):
    dataset_id = forms.IntegerField(widget=forms.HiddenInput)
    name = forms.CharField(
        label=_("Kodinis pavadinimas"),
        help_text=_(
            "Duomenų lauko kodinis pavadinimas. "
            "Galimi simboliai: lotyniškos mažosios raidės, skaičiai ir apatinio pabraukimo (`_`) simbolis."
        ),
    )
    type = forms.ChoiceField(
        label=_("Tipas"),
        choices=TYPES,
        help_text=_(
            "Nurodomas loginis duomenų tipas. Loginis duomenų tipas yra toks tipas, "
            "kurį tikitės gauti publikuojant duomenis per API. Loginis tipas gali skirtis nuo duomenų šaltinio tipo."
        ),
    )
    ref = forms.ModelChoiceField(
        label=_("Ryšys"),
        required=False,
        widget=PropertyRefWidget(attrs={"data-width": "100%", "data-minimum-input-length": 0}),
        queryset=Model.objects.all(),
        help_text=_(
            "Priklauso nuo property.type, nurodo matavimo vienetus, laiko ar vietos tikslumą, "
            "klasifikatorių arba ryšį su kitais modeliais."
        ),
    )
    ref_others = forms.CharField(
        label=_("Ryšys"),
        required=False,
        help_text=_("Savybė nurodo sąryšį su papildomais modeliais."),
    )
    source = forms.CharField(
        label=_("Duomenų šaltinis"),
        required=False,
        help_text=_("Duomenų lauko pavadinimas šaltinyje. Prasmė priklauso nuo resource.type."),
    )
    prepare = forms.CharField(
        label=_("Duomenų transformacija"),
        required=False,
        help_text=_("Formulė skirta duomenų tikrinimui ir transformavimui arba statinės reikšmės pateikimui."),
    )
    uri = forms.CharField(label=_("Klasė"), required=False, help_text=_("Sąsaja su išoriniu žodynu."))
    level = forms.ChoiceField(
        label=_("Brandos lygis"),
        required=False,
        widget=forms.RadioSelect,
        choices=PROPERTY_LEVEL_CHOICES,
        help_text=_("Nurodo duomenų lauko brandos lygį."),
    )
    status = ModelChoiceTypeField(
        label=_("Būsena"),
        required=False,
        queryset=(
            Status.objects.exclude(Q(codename__in=["develop", "completed"]) | Q(codename__isnull=True)).order_by("id")
        ),
        widget=forms.RadioSelect,
        help_text=_("Savybė nurodanti modelio metaduomenų gyvavimo ciklo būseną."),
    )
    visibility = forms.ChoiceField(
        label=_("Metaduomenų matomumas"),
        required=False,
        widget=forms.RadioSelect,
        choices=VISIBILITY_LEVEL_CHOICES,
        help_text=_("Savybė nurodanti modelio laukų metaduomenų matomumo ir prieinamumo lygį."),
    )
    access = forms.ChoiceField(
        label=_("Prieigos lygis"),
        required=False,
        choices=AccessType.choices,
        help_text=_("Nurodo prieigos prie duomenų lygį."),
    )
    eli = forms.URLField(
        label=_("Europos teisės akto identifikatorius (ELI)"),
        required=False,
        help_text=_(
            "Teisės akto identifikavimo standartas, leidžiantis nurodyti ne tik patį teisės akto dokumentą, bet ir konkrečią vietą dokumente. <br> "
            """Pateikti konkrečią vietą teisės akto dokumente: po # pateikite konkrečią vietą: "#17.2" <br>"""
            "Tais atvejais, kai yra keli dokumentai su priedais: "
            """ "#priedas1/17.2" """
            """ "17.2/17.2.5", """
            """kur "priedas1" yra dokumento failo pavadinimas."""
        ),
    )
    title = forms.CharField(
        label=_("Pavadinimas"),
        required=False,
        help_text=_(
            "Duomenų lauko pavadinimas. "
            "Šis pavadinimas yra skirtas skaityti žmonėms ir bus rodomas duomenų laukų sąrašuose ir antraštėse. "
            "Jei nenurodyta, bus naudojamas property kodinis pavadinimas."
        ),
    )
    description = forms.CharField(
        label=_("Aprašymas"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 8}),
        help_text=_("Duomenų lauko aprašymas."),
    )
    type_args = forms.CharField(
        label=_("Tipo parametrai"),
        required=False,
        help_text=_("Nurodo duomenų lauko tipo parametrus."),
    )

    class Meta:
        model = Metadata
        fields = (
            "dataset_id",
            "name",
            "type",
            "type_args",
            "ref",
            "ref_props",
            "ref_others",
            "source",
            "prepare",
            "uri",
            "level",
            "status",
            "visibility",
            "access",
            "eli",
            "title",
            "description",
        )

    ref_props = OrderedModelMultipleChoiceField(
        label=_("Ryšio raktai"),
        required=False,
        widget=RefPropsWidget(attrs={"data-width": "100%", "data-minimum-input-length": 0, "style": "width: 100%"}),
        queryset=Property.objects.all(),
        help_text=_("Savybės iš susieto modelio, kurios naudojamos kaip ryšio raktas."),
    )

    def __init__(
        self,
        user: User | AnonymousUser,
        metadata_version: Version,
        model_uuid: str,
        *args,
        property_uuid: str | None = None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        instance = self.instance if self.instance and self.instance.pk else None
        self.user = user
        self.metadata_version = metadata_version
        self.model_uuid = model_uuid
        self.model_row = element_child(metadata_version, ModelElement, model_uuid)
        self.prop_row = element_child(metadata_version, PropertyElement, property_uuid) if property_uuid else None
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "property-form"
        self.helper.layout = Layout(
            Field("dataset_id"),
            Field("name"),
            Field("type"),
            Field("type_args"),
            Field("ref"),
            Field("ref_props"),
            Field("ref_others"),
            Field("source"),
            Field("prepare"),
            Field("uri"),
            Field("level"),
            Field("status"),
            Field("visibility"),
            Field("access"),
            Field("eli"),
            Field("title"),
            Field("description"),
            Submit(
                "submit",
                _("Redaguoti") if instance else _("Sukurti"),
                css_class="button is-primary",
            ),
        )

        self.initial["dataset_id"] = metadata_version.dataset.pk
        self.initial["level"] = "None"
        self.initial["visibility"] = "None"
        self.initial["status"] = Status.objects.filter(is_default=True).first()
        row = self.prop_row
        # Deferred to 35-1-10: the model link, the key list and the given flag have no element column (spec 6.9).
        legacy = instance.object if instance else None
        if row is not None:
            level = row.level_given
            visibility = visibility_level(row.visibility)
            given = {
                "name": row.name,
                "type": row.type,
                "type_args": row.type_args,
                "source": row.source,
                "prepare": row.prepare,
                "uri": row.uri,
                "level": level if level is not None else "None",
                "visibility": visibility if visibility is not None else "None",
                "access": access_level(row.access),
                "status": Status.objects.filter(codename=row.status).first(),
                "eli": row.eli,
                "title": row.safe_translation_getter("title", any_language=False) or "",
                "description": row.safe_translation_getter("description", any_language=False) or "",
            }
            self.initial.update(given)
            implied = implied_of(metadata_version, property_uuid)
            for name, value in given.items():
                if _is_empty(value) and not _is_empty(implied.get(name)):
                    _set_placeholder(self.fields[name], implied[name])
            self.initial["ref_others"] = row.ref
            self.initial["ref"] = None
        if legacy is not None:
            if legacy.ref_model:
                self.initial["ref"] = legacy.ref_model
                self.initial["ref_props"] = legacy.property_list.order_by("order").values_list("property", flat=True)
                self.initial["ref_others"] = None
            if legacy not in legacy.model.get_props_excluding_base():
                self.fields["name"].widget.attrs["readonly"] = True

        is_open_data_representative = self.user and (
            self.user.is_open_data_representative_for(metadata_version.dataset)
        )

        if is_open_data_representative:
            self.fields["visibility"].choices = [
                (None, _get_level_title(_("Nepasirinkta"))),
                (2, _get_level_title(_("Naudojamas LT lygmeniu (package)"))),
                (3, _get_level_title(_("Naudojamas EU lygmeniu (public)"))),
            ]
            allowed_visibility_values = [choice[0] for choice in self.fields["visibility"].choices]
            if self.initial.get("visibility") not in allowed_visibility_values:
                self.initial["visibility"] = "None"

    def clean_name(self):
        name = self.cleaned_data.get("name")
        if name:
            if not name[0].islower():
                raise ValidationError(_("Pirmas kodinio pavadinimo simbolis turi būti mažoji raidė."))
            elif any([ch.isupper() for ch in name]):
                raise ValidationError(_("Kodiniame pavadinime negali būti naudojamos didžiosios raidės."))
            elif any((not c.isalnum() and c != "_") for c in name):
                raise ValidationError(
                    _(
                        "Pavadinime gali būti mažosios raidės ir skaičiai, "
                        "žodžiai gali būti atskirti _ simboliu, "
                        "jokie kiti simboliai negalimi."
                    )
                )
            elif not name.isascii():
                raise ValidationError(_("Kodiniame pavadinime gali būti naudojamos tik lotyniškos raidės."))
        return name

    def clean_level(self):
        level = self.cleaned_data.get("level")
        if level and level != "None":
            return int(level)
        return None

    def clean_prepare(self):
        prepare = self.cleaned_data.get("prepare")
        props = property_elements(self.metadata_version, self.model_uuid).values_list("name", flat=True)
        if prepare:
            try:
                prepare_ast = spinta_adapter.parse_expression(prepare)
            except ParseError as e:
                raise ValidationError(e)
            _check_prepare_ast(prepare_ast, props)
        return prepare

    def clean_uri(self):
        uri = self.cleaned_data.get("uri")
        if uri:
            _check_uri(uri, self.metadata_version)
        return uri

    def clean_description(self):
        description = self.cleaned_data.get("description")
        if description:
            md = markdown.Markdown()
            try:
                md.convert(description)
            except Exception:
                raise ValidationError(_("Aprašymas neatitinka Markdown formato."))
        return description

    def clean_ref(self):
        type = self.cleaned_data.get("type")
        ref = self.cleaned_data.get("ref")
        if type == "ref" and not ref:
            raise ValidationError(_("Šis laukas yra privalomas."))
        return ref

    def clean_ref_others(self):
        type = self.cleaned_data.get("type")
        ref = self.cleaned_data.get("ref_others") or None
        if ref:
            if type == "date" or type == "datetime":
                if not is_time_unit(ref):
                    raise ValidationError(_("Netinkami matavimo vienetai."))
            elif type == "integer" or type == "number" or type == "geometry":
                if not is_si_unit(ref):
                    raise ValidationError(_("Netinkami matavimo vienetai."))
        return ref

    def clean_access(self):
        access = self.cleaned_data.get("access")
        if access == "":
            return None
        return access

    def clean_visibility(self):
        visibility = self.cleaned_data.get("visibility")
        if visibility == "None":
            return None
        visibility = int(visibility)
        visibility_str = _get_visibility(visibility)

        model_visibility = visibility_level(self.model_row.visibility) if self.model_row else None
        if model_visibility is not None and visibility > model_visibility:
            model_visibility_str = _get_visibility(model_visibility)
            raise ValidationError(
                _("Metaduomenų matomumas '{0}' negali būti didesnis nei duomenų modelio matomumas '{1}'.").format(
                    visibility_str, model_visibility_str
                )
            )
        return visibility


def _param_lines(prepare: str) -> list[str]:
    """The formulas of a param, one per non-empty line (spec 6.9)."""
    return [line.strip() for line in prepare.splitlines() if line.strip()]


class ParamForm(forms.Form):
    """A param of a resource: its name, its source, texts and formulas, one formula per line (spec 6.9; task 35-1-02f).

    The lines are `ParamItemElement` rows; the form reads them from the element rows of `param_uuid`.
    """

    name = forms.CharField(label=_("Kodinis pavadinimas"))
    source = forms.CharField(label=_("Šaltinis"), max_length=255, required=False)
    prepare = forms.CharField(
        label=_("Formulė"),
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text=_("Kiekviena eilutė yra atskira formulė."),
    )
    title = forms.CharField(label=_("Pavadinimas"), required=False)
    description = forms.CharField(label=_("Aprašymas"), required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(
        self,
        *args,
        metadata_version: Version | None = None,
        param_uuid: str | None = None,
        owner_uuid: str | None = None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.metadata_version = metadata_version
        self.owner_uuid = owner_uuid
        self.param_uuid = param_uuid
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "param-form"
        self.helper.layout = Layout(
            Field("name"),
            Field("source"),
            Field("prepare"),
            Field("title"),
            Field("description", rows="2"),
            Submit(
                "submit",
                _("Redaguoti") if param_uuid else _("Sukurti"),
                css_class="button is-primary",
            ),
        )
        if metadata_version is not None and param_uuid:
            self._read_lines(metadata_version, param_uuid)

    def _read_lines(self, metadata_version: Version, param_uuid: str) -> None:
        """The param's name, and its lines joined by newlines, in order (spec 6.9). The source, title and description
        are those of the first line: the form has one set of them for the param.
        """
        row = element_child(metadata_version, ParamElement, param_uuid)
        lines = param_lines(metadata_version, param_uuid)
        if row is not None:
            self.initial["name"] = row.name
        self.initial["prepare"] = "\n".join(line.prepare for line in lines)
        if lines:
            first = lines[0]
            self.initial["source"] = first.source
            self.initial["title"] = first.safe_translation_getter("title", any_language=False) or ""
            self.initial["description"] = first.safe_translation_getter("description", any_language=False) or ""

    def clean_name(self):
        name = self.cleaned_data.get("name")
        if name:
            if not name[0].islower():
                raise ValidationError(_("Pirmas kodinio pavadinimo simbolis turi būti mažoji raidė."))
            elif any((not c.isalnum() and c != "_") for c in name):
                raise ValidationError(
                    _(
                        "Pavadinime gali būti didžiosos/mažosios raidės ir skaičiai, "
                        "žodžiai gali būti atskirti _ simboliu,"
                        "jokie kiti simboliai negalimi."
                    )
                )
            elif not name.isascii():
                raise ValidationError(_("Kodiniame pavadinime gali būti naudojamos tik lotyniškos raidės."))
            if self.metadata_version is not None and self.owner_uuid:
                existing = param_element(self.metadata_version, self.owner_uuid, name)
                if existing is not None and existing.uuid != self.param_uuid:
                    raise ValidationError(_("Šis resurso parametras su tokiu pavadinimu jau yra."))
        return name

    def clean_prepare(self):
        prepare = self.cleaned_data.get("prepare") or ""
        for number, line in enumerate(_param_lines(prepare), 1):
            if len(line) > 255:
                raise ValidationError(_("Formulės %(line)s eilutė ilgesnė nei 255 simboliai.") % {"line": number})
            try:
                spinta_adapter.parse_expression(line)
            except ParseError as e:
                raise ValidationError(
                    _("Formulės %(line)s eilutė neteisinga: %(error)s") % {"line": number, "error": e}
                )
        return prepare

    def clean_description(self):
        description = self.cleaned_data.get("description")
        if description:
            md = markdown.Markdown()
            try:
                md.convert(description)
            except Exception:
                raise ValidationError(_("Aprašymas neatitinka Markdown formato."))
        return description

    def line_values(self) -> list[dict]:
        """The values of the lines to write, in order (spec 6.9)."""
        return param_line_values(
            _param_lines(self.cleaned_data["prepare"]),
            source=self.cleaned_data.get("source") or "",
            title=self.cleaned_data.get("title") or "",
            description=self.cleaned_data.get("description") or "",
        )


class PublishForm(forms.ModelForm):
    number = forms.CharField(
        label=_("Versijos numeris"),
        help_text=_("Formatas pagrindinis.papildomas.pataisa, pvz. 1.2.0."),
    )
    released = forms.DateField(label=_("Įsigalioja"), widget=forms.DateInput(attrs={"type": "date"}))

    class Meta:
        model = Version
        fields = (
            "released",
            "description",
        )

    def __init__(self, dataset, metadata_version, *args, **kwargs):
        self.dataset = dataset
        self.metadata_version = metadata_version
        super().__init__(*args, **kwargs)
        # The root draft has no parent, so its suggestion is 1.0.0. Other drafts suggest the minimum (spec 6.7).
        if metadata_version.parent_id is None:
            self.fields["number"].initial = str(VersionNumber(1, 0, 0))
        elif (minimum := minimum_number(metadata_version)) is not None:
            self.fields["number"].initial = str(minimum)

        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "version-form"
        self.helper.layout = Layout(
            Field("number"),
            Field("released"),
            Field("description"),
            Submit("submit", _("Publikuoti"), css_class="button is-primary"),
        )

    def clean_number(self) -> VersionNumber:
        try:
            return parse_version_number(self.cleaned_data["number"])
        except InvalidVersionNumber:
            raise ValidationError(_("Versijos numeris turi būti formatu pagrindinis.papildomas.pataisa, pvz. 1.2.0."))

    def clean(self):
        cleaned_data = super().clean()
        if (number := cleaned_data.get("number")) is not None:
            for problem in release_problems(self.metadata_version, number):
                self.add_error(problem.field, problem.message)
        return cleaned_data

    def clean_released(self):
        released = self.cleaned_data.get("released")
        if released < (datetime.datetime.today().date() + datetime.timedelta(days=14)):
            raise ValidationError(_("Versija gali įsigalioti ne anksčiau kaip po 2 savaičių."))
        latest_version = self.dataset.dataset_version.exclude(status=VersionStatus.DRAFT).order_by("-created").first()
        if latest_version and released < timezone.localdate(latest_version.released):
            raise ValidationError(_("Versija negali įsigalioti anksčiau už praėjusią versiją."))
        return timezone.make_aware(datetime.datetime.combine(released, datetime.time.min))


class ModelScopeForm(forms.ModelForm):
    dataset_id = forms.IntegerField(widget=forms.HiddenInput)
    ref = forms.CharField(
        label=_("Kodinis pavadinimas"),
        help_text=_("Savybė nurodanti duomenų lauko pavadinimą, modelio atributas. DSA: `ref`"),
    )
    prepare = forms.CharField(
        label=_("Duomenų atranka"),
        required=True,
        help_text=_("Formulė skirta suteikti leidimą modelio laukams. DSA: `prepare`"),
    )
    eli = forms.URLField(
        label=_("Europos teisės akto identifikatorius (ELI)"),
        required=False,
        help_text=_(
            "Teisės akto identifikavimo standartas, leidžiantis nurodyti ne tik patį teisės akto dokumentą, bet ir konkrečią vietą dokumente. <br> "
            """Pateikti konkrečią vietą teisės akto dokumente: po # pateikite konkrečią vietą: "#17.2" <br>"""
            "Tais atvejais, kai yra keli dokumentai su priedais: "
            """ "#priedas1/17.2" """
            """ "17.2/17.2.5", """
            """kur "priedas1" yra dokumento failo pavadinimas. DSA: `eli`"""
        ),
    )
    title = forms.CharField(
        label=_("Pavadinimas"),
        required=False,
        help_text=_(
            "Duomenų lauko pavadinimas. "
            "Šis pavadinimas yra skirtas skaityti žmonėms ir bus rodomas duomenų laukų sąrašuose ir antraštėse. "
            "Jei nenurodyta, bus naudojamas scope kodinis pavadinimas. DSA: `title`"
        ),
    )
    description = forms.CharField(
        label=_("Aprašymas"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 8}),
        help_text=_("Duomenų lauko aprašymas. DSA: `description`"),
    )

    class Meta:
        model = Metadata
        fields = (
            "dataset_id",
            "ref",
            "prepare",
            "eli",
            "title",
            "description",
        )

    def __init__(
        self,
        user: User | AnonymousUser,
        dataset: Dataset,
        *args,
        version=None,
        model_uuid: str = "",
        current: str = "",
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        instance = self.instance if self.instance and self.instance.pk else None
        self.user = user
        # The scope names of the model in `version` are unique (spec 6.2): `current` is the name the scope has now.
        self.version = version
        self.model_uuid = model_uuid
        self.current = current
        self.helper = FormHelper()
        self.helper.attrs["novalidate"] = ""
        self.helper.form_id = "property-form"
        self.helper.layout = Layout(
            Field("dataset_id"),
            Field("ref"),
            Field("prepare"),
            Field("eli"),
            Field("title"),
            Field("description"),
            Submit(
                "submit",
                _("Redaguoti") if instance else _("Sukurti"),
                css_class="button is-primary",
            ),
        )

        self.initial["dataset_id"] = dataset.pk

    def clean_ref(self) -> str:
        ref = self.cleaned_data.get("ref")
        if ref:
            if not ref[0].islower():
                raise ValidationError(_("Pirmas kodinio pavadinimo simbolis turi būti mažoji raidė."))
            elif any([ch.isupper() for ch in ref]):
                raise ValidationError(_("Kodiniame pavadinime negali būti naudojamos didžiosios raidės."))
            elif any((not c.isalnum() and c != "_") for c in ref):
                raise ValidationError(
                    _(
                        "Pavadinime gali būti mažosios raidės ir skaičiai, "
                        "žodžiai gali būti atskirti _ simboliu, "
                        "jokie kiti simboliai negalimi."
                    )
                )
            elif not ref.isascii():
                raise ValidationError(_("Kodiniame pavadinime gali būti naudojamos tik lotyniškos raidės."))
            elif self.version is not None and ref != self.current and scope_element(self.version, self.model_uuid, ref):
                raise ValidationError(_("Šiame modelyje jau yra leidimas su tokiu kodiniu pavadinimu."))
        return ref


class ServiceVersionChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj) -> str:
        return obj.label


class ServiceVersionForm(forms.Form):
    """Selects the service version of a dataset draft (spec 5.7). Blank is the root draft, when there is no release."""

    service_version = ServiceVersionChoiceField(
        label=_("Paslaugos versija"),
        help_text=_("Duomenų rinkinio juodraštis bus paslaugos pasirinktos versijos juodraštyje."),
        queryset=Version.objects.none(),
        required=False,
    )

    def __init__(self, version: Version, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.version = version
        self.service = service_of(version.dataset)
        if self.service is None:
            raise ValueError(f"Dataset {version.dataset_id} is not a child of a UAPI data service.")
        released = self.service.dataset_version.filter(draft=False).order_by("-major", "-minor", "-patch", "-id")
        field = self.fields["service_version"]
        field.queryset = released
        field.required = released.exists()
        field.empty_label = None if field.required else _("Šaknies juodraštis")
        field.initial = latest_released_version(self.service)

    def clean(self):
        cleaned_data = super().clean()
        if "service_version" in self.errors:
            return cleaned_data
        if (target := open_draft_on(self.service, cleaned_data.get("service_version"))) is not None:
            try:
                check_member_conflict(target, self.version)
            except ServiceMemberConflict as exc:
                message = _("Paslaugos juodraštyje jau yra kita šio duomenų rinkinio versija.")
                raise ValidationError({"service_version": message}) from exc
        return cleaned_data

    def save(self) -> ServiceMember:
        return join_service(self.version, self.cleaned_data.get("service_version"))
