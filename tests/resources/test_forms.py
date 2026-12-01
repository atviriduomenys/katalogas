"""The resource form refuses a rename to a name the draft holds (spec 6.2, D-049)."""

import pytest

from tests.structure.helpers import add_distribution_element
from vitrina.datasets.factories import DatasetFactory
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.forms import DatasetResourceForm
from vitrina.structure.factories import get_or_create_root_draft


def _form(dataset, resource, name: str) -> DatasetResourceForm:
    return DatasetResourceForm(dataset, instance=resource, data={"name": name, "status": "", "access": ""})


@pytest.mark.django_db
def test_rename_to_a_name_the_draft_holds_is_a_form_error():
    dataset = DatasetFactory()
    draft = get_or_create_root_draft(dataset)
    add_distribution_element(draft, "held")
    resource = DatasetDistributionFactory(dataset=dataset, name="mine", metadata_version=draft)
    resource.element_uuid = add_distribution_element(draft, "mine").uuid
    resource.save(update_fields=["element_uuid"])

    form = _form(dataset, resource, "held")

    form.is_valid()
    assert "name" in form.errors


@pytest.mark.django_db
def test_rename_to_its_own_name_is_accepted():
    dataset = DatasetFactory()
    draft = get_or_create_root_draft(dataset)
    row = add_distribution_element(draft, "mine")
    resource = DatasetDistributionFactory(dataset=dataset, name="mine", metadata_version=draft, element_uuid=row.uuid)

    form = _form(dataset, resource, "mine")

    form.is_valid()
    assert "name" not in form.errors
