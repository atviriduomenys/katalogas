import re
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _

from vitrina.classifiers.models import Concept
from vitrina.datasets.helpers import get_name_prefixes, match_name_prefix
from vitrina.datasets.models import Dataset, Contact
from vitrina.identifiers.models import Agency
from vitrina.orgs.models import Organization, WhitelistedCodeName
from vitrina.resources.models import Format
from vitrina.structure.element_reads import header_element
from vitrina.structure.models import DatasetHeader, VersionElement
from vitrina.uapi.models import Agent
from vitrina.users.models import User
from vitrina.validators import validate_absolute_uri


DATA_SERVICE_STANDARD_URI = "https://data.gov.lt/id/non-standard/DataServiceStandard"
DATASET_STANDARD_URI = "https://data.gov.lt/id/non-standard/DatasetStandard"

UAPI_CONCEPT_CODE = "UAPI"
JSON_FORMAT = "JSON"


def _current_name(dataset: Dataset) -> str:
    """The name of the header of the dataset's current version (spec 6.9)."""
    version = dataset.latest_version()
    header = header_element(version) if version else None
    return header.name if header else ""


def _validate_vocab_name(name: str, dataset: Dataset | None, organization: Organization | None) -> None:
    _main, vocab_names = get_name_prefixes(organization, dataset, allowed_where=WhitelistedCodeName.VOCAB)
    if not vocab_names:
        raise ValidationError(_("Organizacija neturi leistinų žodynų kodinių pavadinimų."))
    if name not in vocab_names:
        raise ValidationError(
            _("Kodinis APROF pavadinimas turi būti vienas iš leistinų žodynų kodinių pavadinimų: „%(whitelisted)s“.")
            % {"whitelisted": ", ".join(vocab_names)}
        )


def _validate_dataset_prefix(name: str, dataset: Dataset | None, organization: Organization | None) -> None:
    main_prefix, whitelisted = get_name_prefixes(organization, dataset)
    matched_prefix = match_name_prefix(name, [main_prefix] + whitelisted)
    if not matched_prefix:
        if whitelisted:
            message = _(
                "Kodinis pavadinimas turi prasidėti nuo „%(expected)s“ arba vieno iš leidžiamų "
                "kodinio pavadinimo pradžių: „%(whitelisted)s“."
            ) % {"expected": main_prefix, "whitelisted": ", ".join(whitelisted)}
        else:
            message = _("Kodinis pavadinimas turi prasidėti nuo „%(expected)s“.") % {"expected": main_prefix}

        raise ValidationError(message)
    suffix = name[len(matched_prefix) :]

    if not suffix:
        raise ValidationError(_("Po „%(prefix)s“ turi būti bent vienas simbolis.") % {"prefix": matched_prefix})


def validate_dataset_name(
    name: str | None,
    dataset: Dataset | None,
    organization: Organization,
    kind: str = WhitelistedCodeName.DATASET,
) -> None:
    """`kind` is `dataset` (dataset prefixes, D-062) or `vocab` (exact APROF name, D-062)."""
    has_pk = bool(dataset and dataset.pk)
    if kind not in (WhitelistedCodeName.DATASET, WhitelistedCodeName.VOCAB):
        raise ValueError(f"Unknown dataset name kind: {kind}")

    if name:
        if not name.isascii():
            raise ValidationError(_("Kodiniame pavadinime gali būti naudojamos tik lotyniškos raidės."))

        if any(ch.isupper() for ch in name):
            raise ValidationError(_("Kodiniame pavadinime gali būti naudojamos tik mažosios raidės."))

        if kind == WhitelistedCodeName.VOCAB:
            _validate_vocab_name(name, dataset, organization)
        else:
            _validate_dataset_prefix(name, dataset, organization)

        # Every header row of this dataset is its own, in all versions (D-032).
        headers = VersionElement.objects.filter(
            element_type=ContentType.objects.get_for_model(DatasetHeader),
            current_id__isnull=False,
            name=name,
        )
        if has_pk:
            headers = headers.exclude(version__dataset=dataset)

        if headers.exists():
            raise ValidationError(_("Duomenų rinkinys su šiuo kodiniu pavadinimu jau egzistuoja."))

    else:
        if has_pk and _current_name(dataset):
            raise ValidationError(
                _("Kodinis pavadinimas yra privalomas, jei duomenų rinkinys jau turi kodinį pavadinimą.")
            )


def validate_urls(urls: list[str]) -> list[str | None]:
    item_errors = []

    for url in urls:
        if not url:
            item_errors.append(None)
            continue

        try:
            validate_absolute_uri(url)
            item_errors.append(None)
        except ValidationError as e:
            item_errors.append(f"{url}: {e.message}")

    return item_errors


def validate_identifier(identifier: str | None) -> None:
    if not identifier:
        return

    agency = get_object_or_404(Agency, code=Agency.RISR_CODE)
    is_regexp = agency.identifier_validation_type == Agency.IdentifierValidationType.REGEXP

    if is_regexp and (pattern := agency.identifier_validation_options) and not re.fullmatch(pattern, identifier):
        raise ValidationError(agency.identifier_validation_error_message, code="invalid_format")


def set_default_agent_endpoint_fields(cleaned_data: dict[str, Any]) -> dict[str, Any]:
    if not cleaned_data.get("agent"):
        return cleaned_data

    error_template = _("Nepavyko rasti `{0}` pasirinkimų sąraše. Susisiekite su administracija.")

    if not cleaned_data.get("endpoint_type"):
        if not (json_format := Format.objects.filter(title=JSON_FORMAT).first()):
            raise ValidationError(error_template.format(JSON_FORMAT))
        cleaned_data["endpoint_type"] = json_format

    if not cleaned_data.get("conforms_to"):
        if not (uapi_concept := Concept.objects.filter(code=UAPI_CONCEPT_CODE).first()):
            raise ValidationError(error_template.format(UAPI_CONCEPT_CODE))
        cleaned_data["conforms_to"] = uapi_concept

    return cleaned_data


def validate_agent_endpoint_fields(
    agent: Agent | None,
    conforms_to: Concept | None,
    endpoint_url: str | None,
    endpoint_type: Format | None,
    endpoint_description: list[str] | None,
) -> list[tuple[str, str]]:
    errors = []
    if agent:
        if endpoint_url:
            errors.append(("endpoint_url", _("Pasirinkus agentą, šis laukas negali būti užpildytas.")))

        if endpoint_description:
            errors.append(("endpoint_description", _("Pasirinkus agentą, šis laukas negali būti užpildytas.")))

        if endpoint_type and endpoint_type.title != JSON_FORMAT:
            errors.append(
                ("endpoint_type", _("Pasirinkus agentą, API formatas privalo būti '{0}'").format(JSON_FORMAT))
            )

        if conforms_to and conforms_to.code != UAPI_CONCEPT_CODE:
            errors.append(("conforms_to", _("Su agentu susietos paslaugos privalo atitikti UDTS standartą.")))

    else:
        if not endpoint_url:
            errors.append(("agent", _("Pasirinkite agentą, arba nurodykite API adresą.")))
            errors.append(("endpoint_url", _("Pasirinkite agentą, arba nurodykite API adresą.")))

        if conforms_to and conforms_to.code == UAPI_CONCEPT_CODE:
            error_message = _(
                "UDTS standartą atitinkančios paslaugos privalo būti susietos su agentu. "
                "Pasirinkite agentą arba pasirinkite kitą 'Atitinka' lauko reikšmę."
            )
            errors.append(("agent", error_message))

    return errors


def get_contact_form_choices(organization: Organization) -> list[tuple[int, str]]:
    contact_choices = []
    content_type_user = ContentType.objects.get_for_model(User)
    content_type_organization = ContentType.objects.get_for_model(Organization)

    contacts = Contact.objects.filter(organization=organization, deleted__isnull=True).select_related("content_type")

    organization_contacts = []
    user_contacts = []
    other_contacts = []

    for contact in contacts:
        if contact.content_type_id == content_type_organization.id:
            organization_contacts.append(contact)
        elif contact.content_type_id == content_type_user.id:
            user_contacts.append(contact)
        else:
            other_contacts.append(contact)

    organization_ids = [c.object_id for c in organization_contacts if c.object_id]
    user_ids = [c.object_id for c in user_contacts if c.object_id]

    organizations = {
        organization.id: organization for organization in Organization.objects.filter(id__in=organization_ids)
    }
    users = {user.id: user for user in User.objects.filter(id__in=user_ids)}

    for contact in organization_contacts:
        if organization := organizations.get(contact.object_id):
            contact_choices.append((contact.id, organization.title))

    for contact in user_contacts:
        if user := users.get(contact.object_id):
            contact_choices.append((contact.id, user.get_full_name()))

    for contact in other_contacts:
        display_name = contact.contact_name or f"Contact #{contact.id}"
        contact_choices.append((contact.id, display_name))

    return contact_choices
