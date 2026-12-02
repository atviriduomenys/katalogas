"""A KDSA of an information system is named by an `is` row of its organization (spec 2.1 step 7, 4.4; but-02)."""

import pytest
from django.contrib.contenttypes.models import ContentType

from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.comments.models import Comment
from vitrina.datasets.models import DCATResourceSubclass
from vitrina.orgs.factories import WhitelistedCodeNameFactory
from vitrina.structure.models import DatasetHeader, Model, VersionElement

IS_NAME = "datasets/gov/rc/ar"
KDSA = (
    "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
    ",addresses,,,,,,,,,,,,,,,,,\n"
    ",,,,AdminUnit,,,,,,,,,,,,,,\n"
    ",,,,,code,string,,,,,,,open,,,Kodas,,,\n"
)


def _is_dataset(org_name: str = IS_NAME):
    return _dataset(org_name, subclass=DCATResourceSubclass.INFORMATION_SYSTEM)


def _errors(dataset) -> list[str]:
    return list(
        Comment.objects.filter(
            type=Comment.STRUCTURE_ERROR,
            content_type=ContentType.objects.get_for_model(dataset.current_structure),
        ).values_list("body", flat=True)
    )


@pytest.mark.django_db
def test_prefix_is_row_names_the_is_kdsa_and_imports_it():
    dataset = _is_dataset()
    WhitelistedCodeNameFactory(organization=dataset.organization, code_name="addresses", allowed_where=["is"])

    version = _import(dataset, KDSA)

    assert _errors(dataset) == []
    assert VersionElement.objects.filter(version=version, name="addresses/AdminUnit", current_id__isnull=False).exists()
    assert Model.objects.filter(metadata_version=version).exists()


@pytest.mark.django_db
def test_prefix_is_row_keeps_the_catalogue_name_on_the_header():
    dataset = _is_dataset()
    WhitelistedCodeNameFactory(organization=dataset.organization, code_name="addresses", allowed_where=["is"])

    version = _import(dataset, KDSA)
    header = VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    )

    assert header.name == IS_NAME


@pytest.mark.django_db
def test_prefix_is_row_reimport_reuses_the_header():
    dataset = _is_dataset()
    WhitelistedCodeNameFactory(organization=dataset.organization, code_name="addresses", allowed_where=["is"])
    version = _import(dataset, KDSA)
    header_uuid = VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    ).uuid

    _import(dataset, KDSA, version)

    assert _errors(dataset) == []
    headers = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    )
    assert [row.uuid for row in headers] == [header_uuid]


@pytest.mark.django_db
def test_prefix_no_is_row_still_gives_the_name_error():
    dataset = _is_dataset()

    _import(dataset, KDSA)

    assert _errors(dataset) == [f"Kodinis pavadinimas (addresses) nesutampa su rinkinio kodiniu pavadinimu {IS_NAME}."]


@pytest.mark.django_db
def test_prefix_is_row_of_another_organization_does_not_count():
    dataset = _is_dataset()
    other = _is_dataset("datasets/gov/other/ar")
    WhitelistedCodeNameFactory(organization=other.organization, code_name="addresses", allowed_where=["is"])

    _import(dataset, KDSA)

    assert _errors(dataset) == [f"Kodinis pavadinimas (addresses) nesutampa su rinkinio kodiniu pavadinimu {IS_NAME}."]


@pytest.mark.django_db
def test_prefix_is_row_does_not_name_a_dataset_subclass():
    dataset = _dataset("datasets/gov/rc/adp", subclass=DCATResourceSubclass.DATASET)
    WhitelistedCodeNameFactory(organization=dataset.organization, code_name="addresses", allowed_where=["is"])

    _import(dataset, KDSA)

    assert _errors(dataset) == [
        "Kodinis pavadinimas (addresses) nesutampa su rinkinio kodiniu pavadinimu datasets/gov/rc/adp."
    ]
