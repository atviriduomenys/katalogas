"""Dataset name checks per `allowed_where` kind (sl-09, D-062)."""

import pytest
from django.core.exceptions import ValidationError

from vitrina.datasets.factories import DatasetFactory
from tests.datasets.test_catalogue_core_reads import _draft, _header
from vitrina.datasets.form_helpers import validate_dataset_name
from vitrina.orgs.factories import OrganizationFactory, WhitelistedCodeNameFactory

ORG_NAME = "datasets/gov/rc/"


def _organization(*codes: tuple[str, list[str]], name: str = ORG_NAME):
    organization = OrganizationFactory(name=name)
    organization.whitelisted_code_names.all().delete()
    for code_name, allowed_where in codes:
        WhitelistedCodeNameFactory(organization=organization, code_name=code_name, allowed_where=allowed_where)
    return organization


@pytest.mark.django_db
def test_vocab_name_equal_to_a_vocab_row_is_accepted():
    organization = _organization(("locn", ["vocab"]))

    validate_dataset_name("locn", None, organization, kind="vocab")


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["locn_x", "locn/x", "locn-2"])
def test_vocab_name_with_a_suffix_after_a_vocab_row_is_rejected(name):
    organization = _organization(("locn", ["vocab"]))

    with pytest.raises(ValidationError, match="leistinų žodynų"):
        validate_dataset_name(name, None, organization, kind="vocab")


@pytest.mark.django_db
def test_vocab_name_not_a_vocab_row_of_the_organization_is_rejected():
    organization = _organization(("datasets/gov/rc/", ["dataset"]), ("locn", ["vocab"]))

    with pytest.raises(ValidationError, match="leistinų žodynų"):
        validate_dataset_name("dct", None, organization, kind="vocab")


@pytest.mark.django_db
def test_vocab_name_of_another_organization_is_rejected():
    _organization(("locn", ["vocab"]))
    other = _organization(("dct", ["vocab"]), name="datasets/gov/other/")

    with pytest.raises(ValidationError, match="leistinų žodynų"):
        validate_dataset_name("locn", None, other, kind="vocab")


@pytest.mark.django_db
def test_vocab_name_is_rejected_when_the_organization_has_no_vocab_row():
    organization = _organization(("datasets/gov/rc/", ["dataset"]))

    with pytest.raises(ValidationError, match="neturi leistinų žodynų"):
        validate_dataset_name("locn", None, organization, kind="vocab")


@pytest.mark.django_db
def test_vocab_name_is_checked_for_the_dataset_organization_when_none_is_given():
    organization = _organization(("locn", ["vocab"]))
    dataset = DatasetFactory(organization=organization)

    validate_dataset_name("locn", dataset, None, kind="vocab")


@pytest.mark.django_db
def test_vocab_name_check_still_rejects_a_name_another_header_has():
    organization = _organization(("locn", ["vocab"]))
    other = DatasetFactory(organization=organization)
    _header(_draft(other), "locn")

    with pytest.raises(ValidationError, match="jau egzistuoja"):
        validate_dataset_name("locn", None, organization, kind="vocab")


@pytest.mark.django_db
def test_dataset_name_with_a_vocab_prefix_is_rejected():
    organization = _organization(("locn", ["vocab"]))

    with pytest.raises(ValidationError, match="prasidėti"):
        validate_dataset_name("locn/x", None, organization)
    with pytest.raises(ValidationError, match="prasidėti"):
        validate_dataset_name("locn_x", None, organization)


@pytest.mark.django_db
def test_dataset_name_with_an_is_prefix_is_rejected():
    organization = _organization(("addresses", ["is"]))

    with pytest.raises(ValidationError, match="prasidėti"):
        validate_dataset_name("addresses/x", None, organization)


@pytest.mark.django_db
def test_information_system_name_uses_the_organization_namespace_without_an_is_row():
    organization = _organization()

    validate_dataset_name("datasets/gov/rc/ar", None, organization)


@pytest.mark.django_db
def test_information_system_name_outside_the_organization_namespace_is_rejected():
    organization = _organization()

    with pytest.raises(ValidationError, match="prasidėti"):
        validate_dataset_name("datasets/gov/other/ar", None, organization)


@pytest.mark.django_db
def test_unknown_name_kind_is_rejected():
    organization = _organization()

    with pytest.raises(ValueError):
        validate_dataset_name("datasets/gov/rc/ar", None, organization, kind="is")
