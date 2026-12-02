import datetime
import re
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp
from factory.django import FileField

from tests.structure.helpers import metadata_of
from tests.structure.helpers import import_structure
from tests.structure.test_dataset_header import _csv, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.classifiers.models import Status
from vitrina.cms.factories import FilerFileFactory
from vitrina.comments.factories import CommentFactory
from vitrina.comments.models import Comment
from vitrina.datasets.factories import DatasetFactory, DatasetStructureFactory
from vitrina.datasets.models import Dataset
from vitrina.orgs.factories import ViispRepresentativeFactory, OrganizationFactory, WhitelistedCodeNameFactory
from vitrina.orgs.models import WhitelistedCodeName
from vitrina.resources.factories import DatasetDistributionFactory, FileFormat
from vitrina.resources.models import DatasetDistribution
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import (
    Base,
    BaseElement,
    DatasetHeader,
    Enum,
    EnumItem,
    EnumItemElement,
    Metadata,
    Model,
    ModelElement,
    Param,
    ParamItem,
    ParamItemElement,
    Prefix,
    Property,
    PropertyElement,
    PropertyList,
    Version,
    VersionElement,
)
from vitrina.datasets import structure as struct
from vitrina.structure.element_reads import model_average_level, model_elements, resource_element, visibility_level
from vitrina.structure.manifest_build import build_manifest
from vitrina.structure.services import (
    FrozenVersionError,
    _write_legacy_element,
    build_rql_query,
    create_structure_objects,
    generate_mermaid_diagram,
    _generate_mermaid_model_click_links,
    _mermaid_safe,
)
from vitrina.tasks.models import Task
from vitrina.users.factories import UserFactory
from django.http import QueryDict


@pytest.fixture
def setup_default_status_data():
    defaults = [
        ("Discont", "discont"),
        ("Withdrawn", "withdrawn"),
        ("Completed", "completed"),
        ("Deprecated", "deprecated"),
    ]

    for name, codename in defaults:
        Status.objects.get_or_create(codename=codename, defaults={"name": name})


@pytest.mark.parametrize(
    "query_string,kwargs,expected",
    [
        ("", {}, ""),
        ("select(prop)", {}, "select(prop)"),
        ("select(_id,a,b)&sort(-a)", {}, "select(_id,a,b)&sort(-a)"),
        ("prop>5", {}, "prop>5"),
        ('prop="abc"', {}, 'prop="abc"'),
        ("prop=%22A%26B%22", {}, 'prop="A%26B"'),
        ("prop.contains(%22A%26B%22)", {}, 'prop.contains("A%26B")'),
        ("format=csv&select(a)", {"exclude": ("format",)}, "select(a)"),
        ("count()&select(a)&sort(b)&prop=1", {"skip_prefixes": ("select(", "sort(")}, "count()&prop=1"),
    ],
)
def test_build_rql_query(query_string, kwargs, expected):
    assert build_rql_query(QueryDict(query_string), **kwargs) == expected


def _model_named(full_name: str) -> Model:
    """The legacy model whose element row has the full name `full_name` (spec 6.2, D-065)."""
    rows = VersionElement.objects.filter(
        element_type=ContentType.objects.get_for_model(ModelElement), name=full_name, current_id__isnull=False
    )
    return Model.objects.get(metadata_version=rows.get().version, element_uuid=rows.get().uuid)


def _stored_average(dataset: Dataset) -> int | None:
    """The maturity column of `dataset`, read from the table (the instance may be stale after an update)."""
    return Dataset.objects.values_list("average_level", flat=True).get(pk=dataset.pk)


def _model_average(element_uuid: str) -> int | None:
    """The average level of the model element `element_uuid` (spec 5.9), from its element rows and its implied level."""
    row = VersionElement.objects.get(
        element_type=ContentType.objects.get_for_model(ModelElement), uuid=element_uuid, current_id__isnull=False
    )
    return model_average_level(row.version, element_uuid)


def _enum_item_elements(items) -> list[EnumItemElement]:
    """The element rows of the legacy enum `items`, in pk order, by each item's element key (D-072)."""
    element_type = ContentType.objects.get_for_model(EnumItemElement)
    return [
        VersionElement.objects.get(
            version=item.metadata_version, element_type=element_type, uuid=item.element_uuid, current_id__isnull=False
        ).current
        for item in items.order_by("pk")
    ]


def _item_values(items, field: str) -> list:
    """The `field` of the element rows of the legacy enum `items`, in pk order (D-072)."""
    return [getattr(element, field) for element in _enum_item_elements(items)]


def _param_item_values(items, field: str) -> list:
    """The `field` of the element rows of the legacy param `items`, in pk order, by each item's element key (D-073)."""
    element_type = ContentType.objects.get_for_model(ParamItemElement)
    return [
        getattr(
            VersionElement.objects.get(
                version=item.metadata_version,
                element_type=element_type,
                uuid=item.element_uuid,
                current_id__isnull=False,
            ).current,
            field,
        )
        for item in items.order_by("pk")
    ]


def _model_or_property_rows(version, element_model) -> list:
    """The element rows of `element_model` in `version`, in their index order (spec 6.2)."""
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(element_model), current_id__isnull=False
    ).order_by("index")
    return [row.current for row in rows]


def _element_values(version, model: Model, names: tuple[str, ...]) -> list[tuple]:
    """The values of `names` of the properties of the legacy `model`, in their index order."""
    rows = [row for row in _model_or_property_rows(version, PropertyElement) if row.model_uuid == model.element_uuid]
    return [tuple(getattr(row, name) for name in names) for row in rows]


@pytest.mark.django_db
def test_structure_with_file_error(app: DjangoTestApp):
    manifest = "id,dataset,unknown"
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    comments = Comment.objects.filter(content_type=ContentType.objects.get_for_model(structure), object_id=structure.pk)
    assert comments.count() == 1
    assert comments[0].body == "Unrecognized header name 'unknown'."


@pytest.mark.django_db
def test_structure_with_file_error_and_existing_comments(app: DjangoTestApp):
    manifest = "id,dataset,unknown"
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    CommentFactory(
        content_type=ContentType.objects.get_for_model(structure),
        object_id=structure.pk,
        body="Existing error",
        type=Comment.STRUCTURE_ERROR,
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    comments = Comment.objects.filter(content_type=ContentType.objects.get_for_model(structure), object_id=structure.pk)
    assert comments.count() == 1
    assert comments[0].body == "Unrecognized header name 'unknown'."


@pytest.mark.django_db
def test_structure_prefixes(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,spinta,,,,,,,https://github.com/atviriduomenys/spinta/issues/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dcat,,,,,,,http://www.w3.org/ns/dcat#,,,,\n"
        ",,,,,,,dct,,,,,,,http://purl.org/dc/terms/,,,,"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    prefixes = Prefix.objects.all()
    assert prefixes.count() == 3
    assert list(
        prefixes.filter(
            content_type=ContentType.objects.get_for_model(structure.dataset), object_id=structure.dataset.pk
        ).values_list("name", flat=True)
    ) == ["dcat", "dct"]
    assert list(
        prefixes.filter(content_type=ContentType.objects.get_for_model(structure), object_id=structure.pk).values_list(
            "name", flat=True
        )
    ) == ["spinta"]


@pytest.mark.django_db
def test_structure_prefix_after_enum(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ',,,,,,enum,Size,,"SMALL",,,,,,,,,\n'
        ',,,,,,,,,"MEDIUM",,,,,,,,,\n'
        ',,,,,,,,,"BIG",,,,,,,,,\n'
        ",,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dcat,,,,,,,http://www.w3.org/ns/dcat#,,,,\n"
        ",,,,,,,dct,,,,,,,http://purl.org/dc/terms/,,,,"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    prefixes = Prefix.objects.all()
    assert prefixes.count() == 2
    assert list(
        prefixes.filter(
            content_type=ContentType.objects.get_for_model(structure.dataset), object_id=structure.dataset.pk
        ).values_list("name", flat=True)
    ) == ["dcat", "dct"]


@pytest.mark.django_db
def test_structure_datasets(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp1,,,,,,,,,,,,,,,,,\n"
        ",datasets/gov/ivpk/adp2,,,,,,,,,,,,,,,,,\n"
        ",datasets/gov/ivpk/adp3,,,,,,,,,,,,,,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp3")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    metadata_version = create_structure_objects(structure)
    metadata = Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(Dataset), metadata_version=metadata_version
    )
    assert metadata.count() == 1
    assert sorted(list(metadata.values_list("name", flat=True))) == [
        "datasets/gov/ivpk/adp3",
    ]


@pytest.mark.django_db
def test_structure_models_and_props(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ',,,,Licence,,,id,,"page(id)",,,,,,,Licence,,\n'
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,2,,,open,dct:title,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        ",,,,Catalog,,,id,,,,,,,,,Catalog,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))

    structure.dataset.current_structure = structure
    structure.dataset.save()
    metadata_version = create_structure_objects(structure)
    metadata = Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(Dataset), metadata_version=metadata_version
    )
    assert metadata.count() == 1
    assert list(metadata.values_list("name", flat=True)) == ["datasets/gov/ivpk/adp"]

    models = Model.objects.filter(metadata_version=metadata_version)
    assert models.count() == 2
    assert models[0].dataset == structure.dataset
    assert [
        (row.name, row.ref, row.prepare, row.safe_translation_getter("title", any_language=True))
        for row in _model_or_property_rows(metadata_version, ModelElement)
    ] == [
        ("datasets/gov/ivpk/adp/Licence", "id", "page(id)", "Licence"),
        ("datasets/gov/ivpk/adp/Catalog", "id", "", "Catalog"),
    ]

    props = Property.objects.filter(model=models[0], metadata_version=metadata_version)
    assert props.count() == 2
    assert _element_values(metadata_version, models[0], ("name", "type", "level_given", "access", "uri")) == [
        ("id", "integer", 5, "open", "dct:identifier"),
        ("title", "string", 2, "open", "dct:title"),
    ]

    props = Property.objects.filter(model=models[1], metadata_version=metadata_version)
    assert props.count() == 1
    assert _element_values(metadata_version, models[1], ("name", "type", "level_given", "access", "uri")) == [
        ("id", "integer", 5, "open", "dct:identifier"),
    ]


@pytest.mark.django_db
def test_structure_with_base_model(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.w3.org/ns/dcat#,,,,\n"
        ",,,,Base,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        ",,,Base,,,,,,,,,,,,,,,\n"
        ",,,,Catalog,,,,,,,,,,,,,,\n"
        ",,,,,title,string,,,,2,,,open,dct:title,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    models = Model.objects.all()
    assert models.count() == 2
    assert Base.objects.count() == 1
    assert models.filter(base__isnull=False).count() == 1
    assert str(models.filter(base__isnull=False)[0].base) == "datasets/gov/ivpk/adp/Base"


@pytest.mark.django_db
def test_structure_with_base_model_two_manifests(app: DjangoTestApp):
    organization = OrganizationFactory(whitelisted_names=["datasets/gov/rc/"])
    manifest_base = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/rc/ar/apskritis,,,,,,,,,,,,,,,,,\n"
        ",,,,Apskritis,,,adm_kodas,,,4,,,,,,,,\n"
        ",,,,,adm_kodas,integer,,,,4,,,open,,,,,,\n"
        ",,,,,tipas,string,,,,3,,,open,,,,,,\n"
        ",,,,,santrumpa,string,,,,3,,,open,,,,,,\n"
        ",,,,,pavadinimas,string,,,,3,,,open,,,,,\n"
        ",,,,,adm_nuo,date,D,,,4,,,open,,,,,,\n"
    )

    base_structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest_base)),
        dataset=DatasetFactory(organization=organization, metadata="datasets/gov/rc/ar/apskritis"),
    )

    manifest_with_base = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/rc/ar/savivaldybe,,,,,,,,,,,,,,,,,\n"
        ",,,/datasets/gov/rc/ar/apskritis/Apskritis,,,,,,,,,,,,,,,\n"
        ",,,,Savivaldybe,,,sav_kodas,,,4,,,,,,,,\n"
        ",,,,,sav_kodas,integer,,,,4,,,open,,,,,,\n"
        ",,,,,tipas,string,,,,3,,,open,,,,,,\n"
        ",,,,,tipo_santrumpa,string,,,,3,,,open,,,,,,\n"
        ",,,,,pavadinimas,string,,,,3,,,open,,,,,,\n"
        ",,,,,sav_nuo,date,D,,,4,,,open,,,,,,\n"
    )

    structure_with_base = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest_with_base)),
        dataset=DatasetFactory(organization=organization, metadata="datasets/gov/rc/ar/savivaldybe"),
    )

    base_structure.dataset.current_structure = base_structure
    base_structure.dataset.save()
    version = create_structure_objects(base_structure)
    # The base is in a released version of its dataset, as in production (spec 5.8, D-023).
    Version.objects.filter(pk=version.pk).update(draft=False, major=1, minor=0, patch=0)

    structure_with_base.dataset.current_structure = structure_with_base
    structure_with_base.dataset.save()
    create_structure_objects(structure_with_base)

    models = Model.objects.all()
    assert models.count() == 2
    assert Base.objects.count() == 1
    assert models.filter(base__isnull=False).count() == 1
    assert str(models.filter(base__isnull=False)[0].base) == "datasets/gov/rc/ar/apskritis/Apskritis"


@pytest.mark.django_db
def test_structure_with_property_ref(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        "1,,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
        ",,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        ",,,,,continent,ref,Continent[id],,,5,,,open,dct:continent,,,,\n"
        "2,,,,Continent,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    country = Model.objects.filter(element_uuid="1").first()
    continent = Model.objects.filter(element_uuid="2").first()
    props = Property.objects.filter(model=country)
    assert props.count() == 3
    assert props.filter(ref_model__isnull=False).count() == 1
    assert props.filter(ref_model__isnull=False).first().ref_model == continent
    assert [row.property.name for row in props.filter(ref_model__isnull=False).first().property_list.all()] == ["id"]


@pytest.mark.django_db
def test_structure_with_property_ref_two_manifests(app: DjangoTestApp):
    organization = OrganizationFactory(whitelisted_names=["datasets/gov/rc/"])
    ref_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/rc/ar/apskritis,,,,,,,,,,,,,,,,,\n"
        "1,,,,Apskritis,,,adm_kodas,,,4,,,,,,,,\n"
        ",,,,,adm_kodas,integer,,,,4,,,open,,,,,,\n"
        ",,,,,tipas,string,,,,3,,,open,,,,,,\n"
        ",,,,,santrumpa,string,,,,3,,,open,,,,,,\n"
        ",,,,,pavadinimas,string,,,,3,,,open,,,,,\n"
        ",,,,,adm_nuo,date,D,,,4,,,open,,,,,,\n"
    )

    ref_object_structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=ref_manifest)),
        dataset=DatasetFactory(organization=organization, metadata="datasets/gov/rc/ar/apskritis"),
    )

    ref_object_structure.dataset.current_structure = ref_object_structure
    ref_object_structure.dataset.save()
    version = create_structure_objects(ref_object_structure)
    # The reference target is in a released version of its dataset, as in production (spec 6.4, D-023).
    Version.objects.filter(pk=version.pk).update(draft=False, major=1, minor=0, patch=0)

    manifest_with_ref = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/rc/ar/savivaldybe,,,,,,,,,,,,,,,,,\n"
        "2,,,,Savivaldybe,,,sav_kodas,,,4,,,,,,,,\n"
        ",,,,,sav_kodas,integer,,,,4,,,open,,,,,,\n"
        ",,,,,tipas,string,,,,3,,,open,,,,,,\n"
        ",,,,,tipo_santrumpa,string,,,,3,,,open,,,,,,\n"
        ",,,,,pavadinimas,string,,,,3,,,open,,,,,,\n"
        ",,,,,apskritis,ref,/datasets/gov/rc/ar/apskritis/Apskritis,,,4,,,open,,,,,,\n"
        ",,,,,sav_nuo,date,D,,,4,,,open,,,,,,\n"
    )

    structure_with_ref = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest_with_ref)),
        dataset=DatasetFactory(organization=organization, metadata="datasets/gov/rc/ar/savivaldybe"),
    )

    structure_with_ref.dataset.current_structure = structure_with_ref
    structure_with_ref.dataset.save()
    create_structure_objects(structure_with_ref)

    county = Model.objects.filter(element_uuid="1").first()
    municipality = Model.objects.filter(element_uuid="2").first()

    props = Property.objects.filter(model=municipality)
    assert props.count() == 6
    assert props.filter(ref_model__isnull=False).count() == 1
    assert props.filter(ref_model__isnull=False).first().ref_model == county


@pytest.mark.django_db
def test_structure_with_model_ref(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        '1,,,,Country,,,"id,title",,,,,,,,,,,\n'
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
        ",,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        ",,,,,continent,ref,Continent,,,5,,,open,dct:continent,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    country = Model.objects.filter(element_uuid="1").first()
    assert [
        row.property.name
        for row in PropertyList.objects.filter(
            content_type=ContentType.objects.get_for_model(country), object_id=country.pk
        )
    ] == ["id", "title"]


@pytest.mark.django_db
def test_structure_with_denorm_prop(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        "1,,,,Continent,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "2,,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
        ",,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        ",,,,,continent,ref,Continent,,,5,,,open,dct:continent,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "3,,,,City,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
        ",,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        ",,,,,country,ref,Country,,,5,,,open,,,,,,\n"
        ",,,,,country.id,,,,,5,,,open,,,,,,\n"
        ",,,,,country.continent.id,,,,,5,,,open,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    city = Model.objects.filter(element_uuid="3").first()
    props = Property.objects.filter(model=city)
    assert props.count() == 6
    assert props.filter(given=True).count() == 5
    # The implicit parent `country.continent` has no element row, so no name and no `Metadata` row (D-024).
    implicit = props.get(given=False)
    by_name = {prop.name: prop for prop in props if prop.name}
    assert implicit.element_uuid == ""
    assert by_name["country.continent.id"].property_id == implicit.pk
    assert implicit.property_id == by_name["country"].pk
    assert by_name["country.id"].property_id == by_name["country"].pk
    assert by_name["country"].property_id is None


@pytest.mark.django_db
def test_structure_with_existing_structure(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp1,,,,,,,,,,,,,,,,,\n"
        ",,resource1,,,,,,,,,,,,,,,,\n"
        "2,datasets/gov/ivpk/adp2,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        ",,resource2,,,,,,,,,,,,,,,,\n"
        "3,,,,Country,,,,,,,,,,,,,,\n"
        "4,,,,,id,integer,,,,5,,,open,,,Identifikatorius,,,\n"
        "5,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "6,,,,,deprecated,string,,,,5,,,open,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "7,,,,City,,,,,,,,,,,,,,\n"
        "8,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp2")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    metadata_version = create_structure_objects(structure)
    assert Metadata.objects.filter(dataset=structure.dataset, metadata_version=metadata_version).count() == 1

    new_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "2,datasets/gov/ivpk/adp2,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        ",,resource2,,,,,,,,,,,,,,,,\n"
        "3,,,,CountryUpdated,,,,,,,,,,,,,,\n"
        "4,,,,,id,string,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
        "5,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "9,,,,,continent,ref,Continent,,,5,,,open,dct:continent,,,,\n"
    )
    structure.file = FilerFileFactory(file=FileField(filename="file.csv", data=new_manifest))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    metadata_version = create_structure_objects(structure, metadata_version)
    assert Metadata.objects.filter(dataset=structure.dataset, metadata_version=metadata_version).count() == 1
    assert VersionElement.objects.get(version=metadata_version, uuid="2").current.name == "datasets/gov/ivpk/adp2"
    assert Model.objects.get(element_uuid="3").full_name == "datasets/gov/ivpk/adp2/CountryUpdated"
    assert VersionElement.objects.get(version=metadata_version, uuid="4").current.type == "string"
    assert Metadata.objects.filter(uuid="1").count() == 0
    assert Metadata.objects.filter(uuid="6").count() == 0
    assert Metadata.objects.filter(uuid="7").count() == 0
    assert Metadata.objects.filter(uuid="8").count() == 0
    assert Model.objects.filter(element_uuid="7").count() == 0
    assert Property.objects.filter(element_uuid="6").count() == 0
    assert Property.objects.filter(element_uuid="8").count() == 0


@pytest.mark.django_db
def test_structure_with_comments(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,,,comment,type,,,,,,open,,,Dataset comment,,\n"
        "3,,,,Country,,,,,,,,,,,,,,\n"
        "4,,,,,,comment,type,,,,,,open,,,Model comment,,\n"
        "5,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "6,,,,,,comment,type,,,,,,open,,,Property comment,,\n"
        "7,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    metadata_version = VersionFactory(dataset=structure.dataset)
    DatasetDistributionFactory(
        dataset=structure.dataset,
        type="URL",
        download_url="https://get.data.gov.lt/datasets/gov/ivpk/adp/:ns",
        format=FileFormat(title="Saugykla", extension="UAPI"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure, metadata_version)
    assert Metadata.objects.filter(content_type=ContentType.objects.get_for_model(Comment)).count() == 0
    assert Comment.objects.filter(type=Comment.STRUCTURE).count() == 3
    assert Comment.objects.filter(type=Comment.STRUCTURE, element_id__isnull=False).count() == 3
    assert (
        Comment.objects.filter(content_type=ContentType.objects.get_for_model(Dataset)).first().content_object
        == structure.dataset
    )
    assert Comment.objects.filter(
        content_type=ContentType.objects.get_for_model(Model)
    ).first().content_object == Model.objects.get(element_uuid="3")
    assert Comment.objects.filter(
        content_type=ContentType.objects.get_for_model(Property)
    ).first().content_object == Property.objects.get(element_uuid="5")


@pytest.mark.django_db
def test_structure_with_resource_and_existing_distribution(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        "1,,resource,,,,,,http://www.example.com,,,,,,,,,,\n"
        "2,,,,City,,,,,,,,,,,,,,\n"
        "3,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "4,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "5,,,,Country,,,,,,,,,,,,,,\n"
        "6,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    metadata_version = VersionFactory(dataset=structure.dataset)
    distribution = DatasetDistributionFactory(
        dataset=structure.dataset,
        type="URL",
        download_url="http://www.example.com",
        metadata_version=metadata_version,
        element_uuid="1",
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure, metadata_version)

    assert DatasetDistribution.objects.get(element_uuid="1", metadata_version=metadata_version) == distribution
    assert not Metadata.objects.filter(uuid="1").exists()
    assert Model.objects.get(element_uuid="2").distribution == distribution
    assert Model.objects.get(element_uuid="5").distribution == distribution
    assert structure.dataset.status == Dataset.HAS_DATA


@pytest.mark.django_db
def test_structure_with_resource_and_existing_distribution_without_title(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,http://purl.org/dc/terms/,,,,,,\n"
        "1,,resource,,,,,,http://www.example.com,,,,,,,,,,\n"
        "2,,,,City,,,,,,,,,,,,,,\n"
        "3,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "4,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "5,,,,Country,,,,,,,,,,,,,,\n"
        "6,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    metadata_version = VersionFactory(dataset=structure.dataset)
    distribution = DatasetDistributionFactory(
        dataset=structure.dataset,
        type="URL",
        download_url="http://www.example.com",
        title="",
        metadata_version=metadata_version,
        element_uuid="1",
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure, metadata_version=metadata_version)

    distribution.refresh_from_db()
    distribution.set_current_language("lt")
    assert DatasetDistribution.objects.get(element_uuid="1", metadata_version=metadata_version) == distribution
    assert not Metadata.objects.filter(uuid="1").exists()
    assert Model.objects.get(element_uuid="2").distribution == distribution
    assert Model.objects.get(element_uuid="5").distribution == distribution
    assert structure.dataset.status == Dataset.HAS_DATA
    assert distribution.title == "resource"


@pytest.mark.django_db
def test_structure_with_resource_and_without_distribution(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,http://www.purl.org/dc/terms/,,,,,\n"
        "1,,resource,,,,,,http://www.example.com,,,,,,,,,,\n"
        "2,,,,City,,,,,,,,,,,,,,\n"
        "3,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "4,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "5,,,,Country,,,,,,,,,,,,,,\n"
        "6,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    assert DatasetDistribution.objects.count() == 1
    distribution = DatasetDistribution.objects.first()
    assert metadata_of(distribution).count() == 0
    assert resource_element(distribution.metadata_version, distribution.element_uuid).source == "http://www.example.com"
    assert Model.objects.get(element_uuid="2").distribution == distribution
    assert Model.objects.get(element_uuid="5").distribution == distribution
    assert structure.dataset.status == Dataset.HAS_DATA


@pytest.mark.django_db
def test_structure_without_resource_and_existing_distribution(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        "1,,,,City,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "2,,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    metadata_version = VersionFactory(dataset=structure.dataset)
    DatasetDistributionFactory(
        dataset=structure.dataset,
        type="URL",
        download_url="https://get.data.gov.lt/datasets/gov/ivpk/adp/:ns",
        format=FileFormat(title="Saugykla", extension="UAPI"),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure, metadata_version)

    assert DatasetDistribution.objects.count() == 1
    assert Model.objects.get(element_uuid="1").distribution is None
    assert Model.objects.get(element_uuid="2").distribution is None
    assert structure.dataset.status == Dataset.HAS_DATA


@pytest.mark.django_db
def test_structure_without_resource_and_existing_distribution_without_title(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        "1,,,,City,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "2,,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    metadata_version = VersionFactory(dataset=structure.dataset)
    distribution = DatasetDistributionFactory(
        dataset=structure.dataset,
        type="URL",
        download_url="https://get.data.gov.lt/datasets/gov/ivpk/adp/:ns",
        format=FileFormat(title="Saugykla", extension="UAPI"),
        title="adp",
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure, metadata_version)

    distribution.refresh_from_db()
    distribution.set_current_language("lt")
    assert DatasetDistribution.objects.count() == 1
    assert Model.objects.get(element_uuid="1").distribution is None
    assert Model.objects.get(element_uuid="2").distribution is None
    assert structure.dataset.status == Dataset.HAS_DATA
    assert distribution.title == "adp"


@pytest.mark.django_db
def test_structure_without_resource_and_existing_distribution_without_ns(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        "1,,,,City,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "2,,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    metadata_version = VersionFactory(dataset=structure.dataset)
    DatasetDistributionFactory(
        dataset=structure.dataset,
        type="URL",
        download_url="https://get.data.gov.lt/datasets/gov/ivpk/adp/",
        format=FileFormat(title="Saugykla", extension="UAPI"),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure, metadata_version)

    assert DatasetDistribution.objects.count() == 1
    assert Model.objects.get(element_uuid="1").distribution is None
    assert Model.objects.get(element_uuid="2").distribution is None
    assert structure.dataset.status == Dataset.HAS_DATA


@pytest.mark.django_db
def test_structure_without_resource_and_distribution(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        "1,,,,City,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "2,,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    assert DatasetDistribution.objects.count() == 0
    assert Model.objects.count() == 2
    assert structure.dataset.status == Dataset.HAS_DATA


@pytest.mark.django_db
def test_structure_with_enums(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        '2,,,,,,enum,Size,,"SMALL",,,,,,,,,\n'
        '3,,,,,,,,,"MEDIUM",,,,,,,,,\n'
        '4,,,,,,,,,"BIG",,,,,,,,,\n'
        "5,,,,City,,,,,,,,,,,,,,\n"
        "6,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "7,,,,,size,Size,,,,5,,,open,dct:size,,,,\n"
        "8,,,,,type,string,,,,5,,,open,dct:type,,,,\n"
        '9,,,,,,enum,,,"""CREATED""",,,,,,,,,\n'
        '10,,,,,,,,,"""MODIFIED""",,,,,,,,,\n'
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    dataset = structure.dataset
    dataset_enum = Enum.objects.filter(content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk)
    assert dataset_enum.count() == 1
    assert dataset_enum[0].name == "Size"
    assert _item_values(dataset_enum[0].enumitem_set, "prepare") == ["SMALL", "MEDIUM", "BIG"]

    prop = Property.objects.get(element_uuid="8")
    prop_enum = Enum.objects.filter(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk)
    assert prop_enum.count() == 1
    assert prop_enum[0].name == ""
    assert _item_values(prop_enum[0].enumitem_set, "prepare") == ['"CREATED"', '"MODIFIED"']


@pytest.mark.django_db
def test_structure_with_enum_and_null_value(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
        "1,,,,,type,string,,,,5,,,open,dct:type,,,,\n"
        ',,,,,,enum,,,"""CREATED""",,,,,,,,,\n'
        ',,,,,,,,,"""null""",,,,,,,,,\n'
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    prop = Property.objects.get(element_uuid="1")
    prop_enum = Enum.objects.filter(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk)
    assert prop_enum.count() == 1
    assert prop_enum[0].name == ""
    assert _item_values(prop_enum[0].enumitem_set, "prepare") == ['"CREATED"', '"null"']


@pytest.mark.django_db
def test_structure_with_two_enums_with_different_source_same_prepare_create_two_different_enum_items(
    app: DjangoTestApp,
):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "5,,,,City,,,,,,,,,,,,,,\n"
        "6,,,,,id,integer,,,,5,,,open,,,,,\n"
        "8,,,,,type,integer,,,,5,,,open,,,,,\n"
        "9,,,,,,enum,,1,1,,,,,,,,,\n"
        "10,,,,,,,,2,1,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    prop = Property.objects.get(element_uuid="8")
    prop_enum = Enum.objects.filter(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk)
    assert prop_enum.count() == 1
    assert prop_enum[0].name == ""
    assert list(zip(*[_item_values(prop_enum[0].enumitem_set.all(), f) for f in ("source", "prepare")])) == [
        ("1", "1"),
        ("2", "1"),
    ]


@pytest.mark.django_db
def test_structure_with_enum_without_prepare_value_adds_comment_about_error(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
        "1,,,,,type,integer,,,,5,,,,,,,,\n"
        ",,,,,,enum,,one,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    prop = Property.objects.get(element_uuid="1")
    prop_enum = Enum.objects.filter(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk)
    assert prop_enum.count() == 1
    assert prop_enum[0].name == ""
    assert not prop_enum[0].enumitem_set.exists()
    assert list(Comment.objects.filter(type=Comment.STRUCTURE_ERROR).values_list("body", flat=True)) == [
        'Reikšmė "" turi būti integer tipo.',
        'Duomenų reikšmė (source: "one") privalo turėti nurodytą "prepare" stulpelį.',
    ]


@pytest.mark.django_db
def test_structure_with_property_enum_ref_value_adds_comment_about_error(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
        "1,,,,,type,integer,,,,5,,,,,,,,\n"
        ",,,,,,enum,SomeName,,1,,,,,,,,,\n"
        ",,,,,,,,,2,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    prop = Property.objects.get(element_uuid="1")
    prop_enum = Enum.objects.filter(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk)
    assert prop_enum.count() == 1
    assert prop_enum[0].name == ""
    assert _item_values(prop_enum[0].enumitem_set, "prepare") == ["1", "2"]
    assert list(Comment.objects.filter(type=Comment.STRUCTURE_ERROR).values_list("body", flat=True)) == [
        'Reikšmių sąrašas "SomeName" negali turėti pavadinimo (ref), kai yra deklaruojamas savybės dimensijoje.',
    ]


@pytest.mark.django_db
def test_structure_with_enum_with_wrong_type_prepare_adds_comment_about_error(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
        "1,,,,,type,integer,,,,5,,,,,,,,\n"
        ",,,,,,enum,,one,hello,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    assert list(Comment.objects.filter(type=Comment.STRUCTURE_ERROR).values_list("body", flat=True)) == [
        'Reikšmė "hello" turi būti integer tipo.',
    ]


@pytest.mark.django_db
def test_structure_with_boolean_enum_with_invalid_value_adds_comment_about_error(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
        "1,,,,,type,boolean,,,,5,,,,,,,,\n"
        ",,,,,,enum,,taip,taip,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    prop = Property.objects.get(element_uuid="1")
    prop_enum = Enum.objects.filter(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk)
    assert prop_enum.count() == 1
    assert prop_enum[0].name == ""
    assert not prop_enum[0].enumitem_set.exists()
    assert list(Comment.objects.filter(type=Comment.STRUCTURE_ERROR).values_list("body", flat=True)) == [
        'Reikšmė "taip" turi būti boolean tipo. Viena iš: true, false',
    ]


@pytest.mark.django_db
def test_structure_with_params_of_a_dataset_or_a_model_gives_errors_and_no_params(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        '2,,,,,,param,country,,"lt",,,,,,,,,\n'
        '3,,,,,,,,,"lv",,,,,,,,,\n'
        '4,,,,,,,,,"ee",,,,,,,,,\n'
        "5,,,,City,,,,,,,,,,,,,,\n"
        '6,,,,,,param,type,,"created",,,,,,,,,\n'
        '7,,,,,,,,,"modified",,,,,,,,,\n'
        "8,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "9,,,,,type,string,,,,5,,,open,dct:type,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)

    errors = Comment.objects.filter(object_id=version.pk, type=Comment.STRUCTURE_ERROR).values_list("body", flat=True)
    assert len(errors) == 2
    assert any('"country"' in error for error in errors)
    assert any('"type"' in error for error in errors)
    assert not Param.objects.exists()
    assert not ParamItem.objects.exists()


@pytest.mark.django_db
def test_structure_with_deleted_enums(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        "2,,resource,,,,,,,,,,,,,,,,\n"
        '3,,,,,,enum,Size,,"""SMALL""",,,,,,,,,\n'
        '4,,,,,,,,,"""MEDIUM""",,,,,,,,,\n'
        '5,,,,,,,,,"""BIG""",,,,,,,,,\n'
        '6,,,,,,enum,Deprecated,,"""SMALL""",,,,,,,,,\n'
        '7,,,,,,,,,"""MEDIUM""",,,,,,,,,\n'
        '8,,,,,,,,,"""BIG""",,,,,,,,,\n'
        "9,,,,City,,,,,,,,,,,,,,\n"
        "10,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
        "11,,,,,size,Size,,,,5,,,open,dct:size,,,,\n"
        "12,,,,,type,string,,,,5,,,open,dct:type,,,,\n"
        '13,,,,,,enum,,,"""CREATED""",,,,,,,,,\n'
        '14,,,,,,,,,"""MODIFIED""",,,,,,,,,\n'
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    metadata_version = create_structure_objects(structure)
    assert Metadata.objects.filter(dataset=structure.dataset, metadata_version=metadata_version).count() == 1
    assert list(Enum.objects.values_list("name", flat=True)) == ["Size", "Deprecated", ""]
    assert _item_values(EnumItem.objects.filter(enum__name="Size"), "prepare") == [
        '"SMALL"',
        '"MEDIUM"',
        '"BIG"',
    ]
    assert _item_values(EnumItem.objects.filter(enum__name="Deprecated"), "prepare") == [
        '"SMALL"',
        '"MEDIUM"',
        '"BIG"',
    ]
    assert _item_values(EnumItem.objects.filter(enum__name=""), "prepare") == [
        '"CREATED"',
        '"MODIFIED"',
    ]

    new_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        "2,,resource,,,,,,,,,,,,,,,,\n"
        '3,,,,,,enum,Size,,"""SMALL""",,,,,,,,,\n'
        '5,,,,,,,,,"""BIG""",,,,,,,,,\n'
        "9,,,,City,,,,,,,,,,,,,,\n"
        "10,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
        "11,,,,,size,Size,,,,5,,,open,dct:size,,,,\n"
        "12,,,,,type,string,,,,5,,,open,dct:type,,,,\n"
        '13,,,,,,enum,,,"""CREATED""",,,,,,,,,\n'
    )
    structure.file = FilerFileFactory(file=FileField(filename="file.csv", data=new_manifest))
    metadata_version = create_structure_objects(structure, metadata_version)
    assert Metadata.objects.filter(dataset=structure.dataset, metadata_version=metadata_version).count() == 1
    assert list(Enum.objects.values_list("name", flat=True)) == ["Size", ""]
    assert _item_values(EnumItem.objects.filter(enum__name="Size"), "prepare") == [
        '"SMALL"',
        '"BIG"',
    ]
    assert _item_values(EnumItem.objects.filter(enum__name=""), "prepare") == ['"CREATED"']


@pytest.mark.django_db
def test_structure_with_deleted_params(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,resource,,,,,,,,,,,,,,,,\n"
        '3,,,,,,param,Size,,"SMALL",,,,,,,,,\n'
        '4,,,,,,,,,"MEDIUM",,,,,,,,,\n'
        '5,,,,,,,,,"BIG",,,,,,,,,\n'
        '6,,,,,,param,Deprecated,,"SMALL",,,,,,,,,\n'
        '7,,,,,,,,,"MEDIUM",,,,,,,,,\n'
        '8,,,,,,,,,"BIG",,,,,,,,,\n'
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    metadata_version = create_structure_objects(structure)
    assert Metadata.objects.filter(dataset=structure.dataset, metadata_version=metadata_version).count() == 1
    assert list(Param.objects.values_list("name", flat=True)) == ["Size", "Deprecated"]
    assert _param_item_values(ParamItem.objects.filter(param__name="Size"), "prepare") == [
        "SMALL",
        "MEDIUM",
        "BIG",
    ]
    assert _param_item_values(ParamItem.objects.filter(param__name="Deprecated"), "prepare") == [
        "SMALL",
        "MEDIUM",
        "BIG",
    ]

    new_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,resource,,,,,,,,,,,,,,,,\n"
        '3,,,,,,param,Size,,"SMALL",,,,,,,,,\n'
        '5,,,,,,,,,"BIG",,,,,,,,,\n'
    )
    structure.file = FilerFileFactory(file=FileField(filename="file.csv", data=new_manifest))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    metadata_version = create_structure_objects(structure, metadata_version)
    assert Metadata.objects.filter(dataset=structure.dataset, metadata_version=metadata_version).count() == 1
    assert list(Param.objects.values_list("name", flat=True)) == ["Size"]
    assert _param_item_values(ParamItem.objects.filter(param__name="Size"), "prepare") == [
        "SMALL",
        "BIG",
    ]


@pytest.mark.django_db
def test_structure_without_ids__prefixes(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dcat,,,,,,,http://www.w3.org/ns/dcat#,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0

    new_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dcat,,,,,,,http://www.w3.org/ns/dcat#,,,,\n"
    )
    structure.file = FilerFileFactory(file=FileField(filename="file.csv", data=new_manifest))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0


@pytest.mark.django_db
def test_structure_without_ids__enums(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ',,,,,,enum,Size,,"SMALL",,,,,,,,,\n'
        ',,,,,,,,,"BIG",,,,,,,,,\n'
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0

    new_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ',,,,,,enum,Size,,"SMALL",,,,,,,,,\n'
        ',,,,,,,,,"BIG",,,,,,,,,\n'
    )
    structure.file = FilerFileFactory(file=FileField(filename="file.csv", data=new_manifest))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0


@pytest.mark.django_db
def test_structure_without_ids__params(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,case,,,,xml,,https://example.com/case,http(body: xml),,,,,,,,,\n"
        ',,,,,,param,ParamSize,,"SMALL",,,,,,,,,\n'
        ',,,,,,,,,"BIG",,,,,,,,,\n'
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0

    new_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,case,,,,xml,,https://example.com/case,http(body: xml),,,,,,,,,\n"
        ',,,,,,param,ParamSize,,"SMALL",,,,,,,,,\n'
        ',,,,,,,,,"BIG",,,,,,,,,\n'
    )
    structure.file = FilerFileFactory(file=FileField(filename="file.csv", data=new_manifest))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0


@pytest.mark.django_db
def test_structure_without_ids__models(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0

    new_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
    )
    structure.file = FilerFileFactory(file=FileField(filename="file.csv", data=new_manifest))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0


@pytest.mark.django_db
def test_structure_without_ids__properties(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        "2,,,,City,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0

    new_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://www.purl.org/dc/terms/,,,,\n"
        "2,,,,City,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
    )
    structure.file = FilerFileFactory(file=FileField(filename="file.csv", data=new_manifest))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0


@pytest.mark.django_db
def test_structure_without_ids__base(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,Base,,,,,,,,,,,,,,\n"
        ",,,Base,,,,,,,,,,,,,,,\n"
        "3,,,,City,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0

    new_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,Base,,,,,,,,,,,,,,\n"
        ",,,Base,,,,,,,,,,,,,,,\n"
        "3,,,,City,,,,,,,,,,,,,,\n"
    )
    structure.file = FilerFileFactory(file=FileField(filename="file.csv", data=new_manifest))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0


@pytest.mark.django_db
def test_structure_with_existing_prefixes(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dcat,,,,,,,http://www.w3.org/ns/dcat#,,,,\n"
        ",,,,,,prefix,dcat,,,,,,,http://www.w3.org/ns/dcat#,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert list(
        Comment.objects.filter(
            type=Comment.STRUCTURE_ERROR,
            content_type=ContentType.objects.get_for_model(structure),
        ).values_list("body", flat=True)
    ) == ['Prefiksas "dcat" jau egzistuoja.']


@pytest.mark.django_db
def test_structure_with_existing_enums(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ',,,,,,enum,Size,,"SMALL",,,,,,,,,\n'
        ',,,,,,,,,"SMALL",,,,,,,,,\n'
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert list(
        Comment.objects.filter(
            type=Comment.STRUCTURE_ERROR,
            content_type=ContentType.objects.get_for_model(structure),
        ).values_list("body", flat=True)
    ) == ['Galima reikšmė (source: "") "SMALL" jau egzistuoja.']


@pytest.mark.django_db
def test_structure_with_existing_params(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,case,,,,xml,,https://example.com/case,http(body: xml),,,,,,,,,\n"
        ',,,,,,param,ParamSize,,"SMALL",,,,,,,,,\n'
        ',,,,,,,,,"SMALL",,,,,,,,,\n'
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert _param_item_values(ParamItem.objects.filter(param__name="ParamSize"), "prepare") == ["SMALL"]


@pytest.mark.django_db
def test_structure_with_existing_models(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert list(
        Comment.objects.filter(
            type=Comment.STRUCTURE_ERROR,
            content_type=ContentType.objects.get_for_model(structure),
        ).values_list("body", flat=True)
    ) == ['Modelis "datasets/gov/ivpk/adp/City" jau egzistuoja.']


@pytest.mark.django_db
def test_structure_with_existing_properties(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,,,Identifikatorius,,\n"
        ",,,,,id,integer,,,,5,,,open,,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert list(
        Comment.objects.filter(
            type=Comment.STRUCTURE_ERROR,
            content_type=ContentType.objects.get_for_model(Model),
        ).values_list("body", flat=True)
    ) == ['Savybė "id" jau egzistuoja.']


@pytest.mark.django_db
def test_structure_with_existing_dataset(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,resource1,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,,,Identifikatorius,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(organization=OrganizationFactory(whitelisted_names=["datasets/gov/ivpk/"])),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0
    assert Metadata.objects.filter(dataset=structure.dataset, metadata_version=version).count() == 1

    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,resource1,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,,,Identifikatorius,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(organization=structure.dataset.organization),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    before = Metadata.objects.filter(dataset=structure.dataset).count()
    create_structure_objects(structure)
    assert list(
        Comment.objects.filter(
            type=Comment.STRUCTURE_ERROR,
            content_type=ContentType.objects.get_for_model(structure),
        ).values_list("body", flat=True)
    ) == ['Duomenų išteklius "datasets/gov/ivpk/adp" jau egzistuoja.']
    assert Metadata.objects.filter(dataset=structure.dataset).count() == before


@pytest.mark.django_db
def test_same_manifest_name_blocked_across_two_datasets(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,resource1,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,,,Identifikatorius,,,\n"
    )
    org = OrganizationFactory(whitelisted_names=["datasets/gov/ivpk/"])

    structure1 = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(organization=org),
    )
    structure1.dataset.current_structure = structure1
    structure1.dataset.save()
    create_structure_objects(structure1)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0

    structure2 = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(organization=org),
    )
    structure2.dataset.current_structure = structure2
    structure2.dataset.save()
    before = Metadata.objects.filter(dataset=structure2.dataset).count()
    create_structure_objects(structure2)
    assert list(
        Comment.objects.filter(
            type=Comment.STRUCTURE_ERROR,
            content_type=ContentType.objects.get_for_model(structure2),
        ).values_list("body", flat=True)
    ) == ['Duomenų išteklius "datasets/gov/ivpk/adp" jau egzistuoja.']
    assert Metadata.objects.filter(dataset=structure2.dataset).count() == before


@pytest.mark.django_db
def test_reimport_after_publish_does_not_fail(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,resource1,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,,,Identifikatorius,,,\n"
    )
    user = UserFactory(is_staff=True)
    app.set_user(user)

    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(organization=OrganizationFactory(whitelisted_names=["datasets/gov/ivpk/"])),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    draft_version = create_structure_objects(structure)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0

    form = app.get(reverse("version-create", args=[structure.dataset.pk, draft_version.pk])).forms["version-form"]
    form["number"] = "1.0.0"
    form["released"] = datetime.date.today() + datetime.timedelta(days=15)
    form.submit()
    draft_version.refresh_from_db()
    assert draft_version.draft is False

    structure2 = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=structure.dataset,
    )
    structure.dataset.current_structure = structure2
    structure.dataset.save()
    create_structure_objects(structure2)
    assert (
        Comment.objects.filter(
            type=Comment.STRUCTURE_ERROR,
            content_type=ContentType.objects.get_for_model(structure2),
        ).count()
        == 0
    )


@pytest.mark.django_db
def test_structure_with_invalid_prefix_no_whitelist(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/test/adp,,,,,,,,,,,,,,,,,\n"
        ",,resource1,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,,,Identifikatorius,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(organization=OrganizationFactory(name="datasets/gov/other")),
    )
    WhitelistedCodeName.objects.filter(organization=structure.dataset.organization).delete()
    structure.dataset.current_structure = structure
    structure.dataset.save()
    dataset_name = structure.dataset.name
    create_structure_objects(structure)
    assert list(
        Comment.objects.filter(
            type=Comment.STRUCTURE_ERROR,
            content_type=ContentType.objects.get_for_model(structure),
        ).values_list("body", flat=True)
    ) == [f"Kodinis pavadinimas (datasets/gov/test/adp) nesutampa su rinkinio kodiniu pavadinimu {dataset_name}."]


@pytest.mark.django_db
def test_structure_with_invalid_prefix_with_whitelist(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/test/adp,,,,,,,,,,,,,,,,,\n"
        ",,resource1,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,,,Identifikatorius,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            organization=OrganizationFactory(name="datasets/gov/other", whitelisted_names=["datasets/gov/allowed/"])
        ),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    dataset_name = structure.dataset.name
    create_structure_objects(structure)
    assert list(
        Comment.objects.filter(
            type=Comment.STRUCTURE_ERROR,
            content_type=ContentType.objects.get_for_model(structure),
        ).values_list("body", flat=True)
    ) == [f"Kodinis pavadinimas (datasets/gov/test/adp) nesutampa su rinkinio kodiniu pavadinimu {dataset_name}."]


@pytest.mark.django_db
def test_structure_with_deleted_base(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,Base,,,,,,,,,,,,,,\n"
        "3,,,Base,,,,,,,,,,,,,,,\n"
        "4,,,,City,,,,,,,,,,,,,,\n"
        "5,,,,Country,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)
    assert Base.objects.count() == 1
    assert Base.objects.get(element_uuid="3").model == Model.objects.get(element_uuid="2")
    assert Model.objects.get(element_uuid="4").base == Base.objects.get(element_uuid="3")
    assert Model.objects.get(element_uuid="5").base == Base.objects.get(element_uuid="3")

    new_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,Base,,,,,,,,,,,,,,\n"
        "4,,,,City,,,,,,,,,,,,,,\n"
        "5,,,,Country,,,,,,,,,,,,,,\n"
    )
    structure.file = FilerFileFactory(file=FileField(filename="file.csv", data=new_manifest))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure, version)

    assert Base.objects.count() == 0
    assert Model.objects.get(element_uuid="4").base is None
    assert Model.objects.get(element_uuid="5").base is None


@pytest.mark.django_db
def test_average_level(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "1,,,,Base,,,,,,4,,,,,,,,,\n"
        ",,,Base,,,,,,,4,,,,,,,,,\n"
        "2,,,,City,,,,,,5,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,,,,,,,\n"
        ",,,,,title,string,,,,5,,,,,,,,,\n"
        ",,,,,country,ref,Country,,,4,,,,,,,,,\n"
        "3,,,,Country,,,,,,4,,,,,,,,,\n"
        ",,,,,id,integer,,,,3,,,,,,,,,\n"
        ",,,,,title,string,,,,2,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert _stored_average(structure.dataset) == 4
    build_manifest(
        metadata_of(structure.dataset).first().metadata_version
    )  # the implied level comes with the manifest (5.9)
    assert _model_average("1") == 4
    assert _model_average("2") == 5
    assert _model_average("3") == 3


@pytest.mark.django_db
def test_average_level_without_given_level(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        "1,,,,Base,,,,,,,,,,,,,,\n"  # level 3
        ",,,Base,,,,,,,,,,,,,,,\n"  # level 3
        "2,,,,City,,,,,,,,,,,,,,\n"  # level 3
        ",,,,,id,integer,,,,,,,,dcat:id,,,\n"  # level 3
        ",,,,,country1,ref,Country,,,,,,,,,,,\n"  # level 4
        ",,,,,country2,ref,Country,,,,,,,dcat:country,,,,\n"  # level 5
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    build_manifest(metadata_of(structure.dataset).first().metadata_version)
    # Field levels 3, 3, 3, 3, 4, 5 average to 3.5, which rounds to 4 (the average of each model, 5.9). The implied
    # levels are written by the Manifest build, so the dataset average is taken then (spec 5.9, 6.5).
    assert _stored_average(structure.dataset) == 4
    assert _model_average("1") == 3
    assert _model_average("2") == 4


@pytest.mark.django_db
def test_implied_level_of_a_row_with_no_given_level_is_the_legacy_default(app: DjangoTestApp):
    # D-085: a model, property or base with no given level has the legacy default as its implied level (5 with ref and
    # uri, 4 with ref, else 3), over Spinta's value. A given level is not replaced.
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        "1,,,,Plain,,,,,,,,,,,,,,\n"
        ",,,,,plain,string,,,,,,,,,,,,\n"
        ",,,,,given,string,,,,1,,,,,,,,\n"
        ",,,,,ref_only,ref,Country,,,,,,,,,,,\n"
        ",,,,,ref_uri,ref,Country,,,,,,,dcat:country,,,,\n"
        ",,,Plain,,,,plain,,,,,,,,,,\n"
        "2,,,,Linked,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    build_manifest(metadata_of(structure.dataset).first().metadata_version)
    implied = {
        f"{row.current.__class__.__name__}:{row.current.name}": (row.implied or {}).get("level")
        for row in VersionElement.objects.filter(
            element_type__in=[
                ContentType.objects.get_for_model(ModelElement),
                ContentType.objects.get_for_model(PropertyElement),
                ContentType.objects.get_for_model(BaseElement),
            ],
            current_id__isnull=False,
        )
    }
    assert implied == {
        "ModelElement:datasets/gov/ivpk/adp/Plain": 3,
        "ModelElement:datasets/gov/ivpk/adp/Linked": 3,
        "PropertyElement:plain": 3,
        "PropertyElement:given": 1,
        "PropertyElement:ref_only": 4,
        "PropertyElement:ref_uri": 5,
        "BaseElement:datasets/gov/ivpk/adp/Plain": 4,
    }


@pytest.mark.django_db
def test_dataset_average_level_is_rounded(app: DjangoTestApp):
    # Field levels average to 4 + 4 + 4 + 3 = 15 / 4 = 3.75, which must round to 4
    # (not truncate to 3), so the list/filter value matches Model.update_level rounding.
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "1,,,,City,,,,,,4,,,,,,,,,\n"
        ",,,,,id,integer,,,,4,,,,,,,,,\n"
        ",,,,,title,string,,,,4,,,,,,,,,\n"
        ",,,,,code,string,,,,3,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert _stored_average(structure.dataset) == 4
    structure.dataset.refresh_from_db()
    assert structure.dataset.get_level() == 4


@pytest.mark.django_db
def test_uri_format(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        "2,,,,City,,,,,,,,,,dct:City,,,,\n"
        "3,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "4,,,,Country,,,,,,,,,,https://example.com#Country,,,,\n"
        "5,,,,,id,integer,,,,5,,,open,,https://example.com#id,Identifikatorius,,\n"
        "6,,,,Continent,,,,,,,,,,dct.Continent,,,,\n"
        "7,,,,,id,integer,,,,5,,,open,dct.identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert (
        list(
            Comment.objects.filter(
                content_type=ContentType.objects.get_for_model(Model),
                object_id=Model.objects.get(element_uuid="2").pk,
                type=Comment.STRUCTURE_ERROR,
            ).values_list("body", flat=True)
        )
        == []
    )
    assert (
        list(
            Comment.objects.filter(
                content_type=ContentType.objects.get_for_model(Property),
                object_id=Property.objects.get(element_uuid="3").pk,
                type=Comment.STRUCTURE_ERROR,
            ).values_list("body", flat=True)
        )
        == []
    )
    assert (
        list(
            Comment.objects.filter(
                content_type=ContentType.objects.get_for_model(Model),
                object_id=Model.objects.get(element_uuid="4").pk,
                type=Comment.STRUCTURE_ERROR,
            ).values_list("body", flat=True)
        )
        == []
    )
    assert (
        list(
            Comment.objects.filter(
                content_type=ContentType.objects.get_for_model(Property),
                object_id=Property.objects.get(element_uuid="5").pk,
                type=Comment.STRUCTURE_ERROR,
            ).values_list("body", flat=True)
        )
        == []
    )
    assert list(
        Comment.objects.filter(
            content_type=ContentType.objects.get_for_model(Model),
            object_id=Model.objects.get(element_uuid="6").pk,
            type=Comment.STRUCTURE_ERROR,
        ).values_list("body", flat=True)
    ) == ['Neteisingas uri "dct.Continent" formatas.']
    assert list(
        Comment.objects.filter(
            content_type=ContentType.objects.get_for_model(Property),
            object_id=Property.objects.get(element_uuid="7").pk,
            type=Comment.STRUCTURE_ERROR,
        ).values_list("body", flat=True)
    ) == ['Neteisingas uri "dct.identifier" formatas.']


@pytest.mark.django_db
def test_uri_prefix(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dcat,,,,,,,http://www.w3.org/ns/dcat#,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,City,,,,,,,,,,dcat:City,,,,\n"
        "3,,,,,id,integer,,,,5,,,open,dcat:identifier,,Identifikatorius,,\n"
        "4,,,,Country,,,,,,,,,,dct:Country,,,,\n"
        "5,,,,,id,integer,,,,5,,,open,dct:integer,,Identifikatorius,,\n"
        "6,,,,Continent,,,,,,,,,,spinta:Continent,,,,\n"
        "7,,,,,id,integer,,,,5,,,open,spinta:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    assert (
        list(
            Comment.objects.filter(
                content_type=ContentType.objects.get_for_model(Model),
                object_id=Model.objects.get(element_uuid="2").pk,
                type=Comment.STRUCTURE_ERROR,
            ).values_list("body", flat=True)
        )
        == []
    )
    assert (
        list(
            Comment.objects.filter(
                content_type=ContentType.objects.get_for_model(Property),
                object_id=Property.objects.get(element_uuid="3").pk,
                type=Comment.STRUCTURE_ERROR,
            ).values_list("body", flat=True)
        )
        == []
    )
    assert (
        list(
            Comment.objects.filter(
                content_type=ContentType.objects.get_for_model(Model),
                object_id=Model.objects.get(element_uuid="4").pk,
                type=Comment.STRUCTURE_ERROR,
            ).values_list("body", flat=True)
        )
        == []
    )
    assert (
        list(
            Comment.objects.filter(
                content_type=ContentType.objects.get_for_model(Property),
                object_id=Property.objects.get(element_uuid="5").pk,
                type=Comment.STRUCTURE_ERROR,
            ).values_list("body", flat=True)
        )
        == []
    )
    assert list(
        Comment.objects.filter(
            content_type=ContentType.objects.get_for_model(Model),
            object_id=Model.objects.get(element_uuid="6").pk,
            type=Comment.STRUCTURE_ERROR,
        ).values_list("body", flat=True)
    ) == ['Prefiksas "spinta" duomenų ištekliuje neegzistuoja.']
    assert list(
        Comment.objects.filter(
            content_type=ContentType.objects.get_for_model(Property),
            object_id=Property.objects.get(element_uuid="7").pk,
            type=Comment.STRUCTURE_ERROR,
        ).values_list("body", flat=True)
    ) == ['Prefiksas "spinta" duomenų ištekliuje neegzistuoja.']


@pytest.mark.django_db
def test_structure_export__dataset_name(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,,,,,,prefix,spinta,,,,,,,,https://github.com/atviriduomenys/spinta/issues/,,,\n"
        "2,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "3,,,,,,prefix,dcat,,,,,,,,http://www.w3.org/ns/dcat#,,,\n"
        "4,,,,,,,dct,,,,,,,,http://purl.org/dc/terms/,,,"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = VersionFactory(dataset=structure.dataset, status=VersionStatus.DRAFT)
    version.major = 3
    version.save()
    create_structure_objects(structure, version)
    version.status = VersionStatus.PRE_RELEASE
    version.draft = False
    version.save()
    resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, version.pk]))
    assert "datasets/gov/ivpk/adp/3" in resp.text


@pytest.mark.django_db
@pytest.mark.parametrize("use_version", [False, True])
@pytest.mark.xfail(strict=True, reason="Spinta writer drops golden blank rows (task 54, section 2)")
def test_structure_export__prefixes(app: DjangoTestApp, use_version):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,,,,,,prefix,spinta,,,,,,,,https://github.com/atviriduomenys/spinta/issues/,,,\n"
        "2,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "3,,,,,,prefix,dcat,,,,,,,,http://www.w3.org/ns/dcat#,,,\n"
        "4,,,,,,,dct,,,,,,,,http://purl.org/dc/terms/,,,"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()

    if use_version:
        metadata_version = VersionFactory(dataset=structure.dataset)
        import_structure(structure, metadata_version)
        resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, metadata_version.pk]))
    else:
        import_structure(structure)
        resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))

    assert resp.text == (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,,,,,,prefix,spinta,,,,,,,,,,https://github.com/atviriduomenys/spinta/issues/,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "2,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        "3,,,,,,prefix,dcat,,,,,,,,,,http://www.w3.org/ns/dcat#,,,\r\n"
        "4,,,,,,,dct,,,,,,,,,,http://purl.org/dc/terms/,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
    )


@pytest.mark.django_db
def test_structure_export__with_resource_params(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        "2,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "3,,rc_wsdl,,,,wsdl,,https://test-data.data.gov.lt/api/v1/rc/get-data/?wsdl,,,,,,,,,,\n"
        "4,,get_data,,,,soap,,Get.GetPort.GetPort.GetData,wsdl(rc_wsdl),,,,,,,,,\n"
        "5,,,,,,param,action_type,input/ActionType,,,,,,,,,,\n"
        "6,,,,Country,,,,,,,,,,,,,,\n"
        "7,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "8,,,,,title,string,,,,5,,,private,dct:title,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()

    version = metadata_of(structure.dataset).first().metadata_version
    import_structure(structure, version)

    resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, version.pk]))
    assert resp.text == (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,,,,,,prefix,dct,,,,,,,,,,http://purl.org/dc/terms/,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "2,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        "3,,rc_wsdl,,,,wsdl,,https://test-data.data.gov.lt/api/v1/rc/get-data/?wsdl,,,,,,,,,,,rc_wsdl,\r\n"
        "4,,get_data,,,,soap,,Get.GetPort.GetPort.GetData,,wsdl(rc_wsdl),,,,,,,,,get_data,\r\n"
        "5,,,,,,param,action_type,input/ActionType,,,,,,develop,,,,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "6,,,,Country,,,,,,,,,,develop,,,,,,\r\n"
        "7,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
        "8,,,,,title,string,,,,,,,5,develop,,private,dct:title,,,\r\n"
    )


@pytest.mark.django_db
@pytest.mark.xfail(strict=True, reason="Spinta rejects the input, export answers 409 (task 54, section 4)")
def test_structure_export__multiple_versions(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    dataset = DatasetFactory(
        title="Multi-Version Dataset",
        description="Dataset with multiple versions",
        organization=OrganizationFactory(whitelisted_names=["datasets/gov/test/"]),
        metadata="datasets/gov/test/multi",
    )

    # Version 1: one model, one property, one prefix, one enum, and one param
    version1 = VersionFactory(dataset=dataset, version=1)
    manifest_v1 = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/test/multi,,,,,,,,,,,,,,,,Multi-Version Dataset,Multi-Version Dataset description\n"
        "2,,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
        '3,,,,,,enum,Status,,"ACTIVE",,,,,,,,,\n'
        '4,,,,,,param,Filter,,"all",,,,,,,,,\n'
        "5,,,,Person,,,id,,,,,,,,,,,Person Model,\n"
        "6,,,,,id,integer,,,,,5,,,open,dct:identifier,,Person ID,"
    )
    structure_v1 = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="v1.csv", data=manifest_v1)), dataset=dataset
    )
    dataset.current_structure = structure_v1
    dataset.save()
    import_structure(structure_v1, version1)

    # Version 2: Add another prefix, enum item, param item, property to Person, and add City model
    version2 = VersionFactory(dataset=dataset, version=2)
    manifest_v2 = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/test/multi,,,,,,,,,,,,,,,,Multi-Version Dataset,Multi-Version Dataset description\n"
        "2,,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
        "3,,,,,,prefix,dcat,,,,,,,,http://www.w3.org/ns/dcat#,,,\n"
        '4,,,,,,enum,Status,,"ACTIVE",,,,,,,,,\n'
        '5,,,,,,,,,"INACTIVE",,,,,,,,,\n'
        '6,,,,,,param,Filter,,"all",,,,,,,,,\n'
        '7,,,,,,,,,"recent",,,,,,,,,\n'
        "8,,,,Person,,,id,,,,,,,,,,,Person Model,\n"
        "9,,,,,id,integer,,,,,5,,,open,dct:identifier,,Person ID,\n"
        "10,,,,,name,string,,,,,2,,,open,dct:title,,Person Name,\n"
        "11,,,,City,,,id,,,,,,,,,,,City Model,\n"
        "12,,,,,id,integer,,,,,5,,,open,dct:identifier,,City ID,"
    )
    structure_v2 = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="v2.csv", data=manifest_v2)), dataset=dataset
    )
    dataset.current_structure = structure_v2
    dataset.save()
    import_structure(structure_v2, version2)

    # Version 3: Add another prefix, enum, param, property to City, and add Country model
    version3 = VersionFactory(dataset=dataset, version=3)
    manifest_v3 = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/test/multi,,,,,,,,,,,,,,,,Multi-Version Dataset,Multi-Version Dataset description\n"
        "2,,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
        "3,,,,,,prefix,dcat,,,,,,,,http://www.w3.org/ns/dcat#,,,\n"
        "4,,,,,,prefix,foaf,,,,,,,,http://xmlns.com/foaf/0.1/,,,\n"
        '5,,,,,,enum,Status,,"ACTIVE",,,,,,,,,\n'
        '6,,,,,,,,,"INACTIVE",,,,,,,,,\n'
        '7,,,,,,enum,Priority,,"HIGH",,,,,,,,,\n'
        '8,,,,,,param,Filter,,"all",,,,,,,,,\n'
        '9,,,,,,,,,"recent",,,,,,,,,\n'
        '10,,,,,,param,Sort,,"name",,,,,,,,,\n'
        "11,,,,Person,,,id,,,,,,,,,,,Person Model,\n"
        "12,,,,,id,integer,,,,,5,,,open,dct:identifier,,Person ID,\n"
        "13,,,,,name,string,,,,,2,,,open,dct:title,,Person Name,\n"
        "14,,,,City,,,id,,,,,,,,,,,City Model,\n"
        "15,,,,,id,integer,,,,,5,,,open,dct:identifier,,City ID,\n"
        "16,,,,,name,string,,,,,2,,,open,dct:title,,City Name,\n"
        "17,,,,Country,,,id,,,,,,,,,,,Country Model,\n"
        "18,,,,,id,integer,,,,,5,,,open,dct:identifier,,Country ID,"
    )
    structure_v3 = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="v3.csv", data=manifest_v3)), dataset=dataset
    )
    dataset.current_structure = structure_v3
    dataset.save()
    import_structure(structure_v3, version3)

    version_expectations = {
        version1: {
            "present": {
                "models": ["Person"],
                "properties": ["Person ID"],
                "prefixes": ["dct"],
                "enums": ["Status"],
                "enum_values": ["ACTIVE"],
                "params": ["Filter"],
                "param_values": ["all"],
            },
            "absent": {
                "models": ["City", "Country"],
                "properties": ["Person Name", "City ID", "City Name", "Country ID"],
                "prefixes": ["dcat", "foaf"],
                "enums": ["Priority"],
                "enum_values": ["INACTIVE", "HIGH"],
                "params": ["Sort"],
                "param_values": ["recent"],
            },
        },
        version2: {
            "present": {
                "models": ["Person", "City"],
                "properties": ["Person ID", "Person Name", "City ID"],
                "prefixes": ["dct", "dcat"],
                "enums": ["Status"],
                "enum_values": ["ACTIVE", "INACTIVE"],
                "params": ["Filter"],
                "param_values": ["all", "recent"],
            },
            "absent": {
                "models": ["Country"],
                "properties": ["City Name", "Country ID"],
                "prefixes": ["foaf"],
                "enums": ["Priority"],
                "enum_values": ["HIGH"],
                "params": ["Sort"],
            },
        },
        version3: {
            "present": {
                "models": ["Person", "City", "Country"],
                "properties": ["Person ID", "Person Name", "City ID", "City Name", "Country ID"],
                "prefixes": ["dct", "dcat", "foaf"],
                "enums": ["Status", "Priority"],
                "enum_values": ["ACTIVE", "INACTIVE", "HIGH"],
                "params": ["Filter", "Sort"],
                "param_values": ["all", "recent"],
            },
            "absent": {},
        },
    }

    exports = {}
    for version, expectations in version_expectations.items():
        resp = app.get(reverse("dataset-structure-export", args=[dataset.pk, version.pk]))
        exports[version] = resp.text
        text = resp.text

        for category, items in expectations["present"].items():
            for item in items:
                msg = f"Version {version.version}: Expected '{item}' in {category} but not found"
                assert item in text, msg

        for category, items in expectations["absent"].items():
            for item in items:
                msg = f"Version {version.version}: Unexpected '{item}' found in {category}"
                assert item not in text, msg

    assert exports[version1] != exports[version2], "Version 1 and Version 2 exports should be different"
    assert exports[version2] != exports[version3], "Version 2 and Version 3 exports should be different"
    assert exports[version1] != exports[version3], "Version 1 and Version 3 exports should be different"


@pytest.mark.django_db
@pytest.mark.parametrize("use_version", [False, True])
@pytest.mark.xfail(strict=True, reason="Spinta writer drops golden blank rows (task 54, section 2)")
def test_structure_export__models_and_props(app: DjangoTestApp, use_version):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
        "3,,resource,,,,,,http://www.example.com,,,,,,,,,Title,Description\n"
        "4,,,,Licence,,,id,,page(id),,,,,,,,Licence,\n"
        "5,,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifikatorius,\n"
        "6,,,,,title,string,,,,,2,,,open,dct:title,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "7,,,,Catalog,,,id,,,,,,,,,,Catalog,\n"
        "8,,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifikatorius,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()

    expected_output = (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        "2,,,,,,prefix,dct,,,,,,,,,,http://purl.org/dc/terms/,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,resource,,,,,,http://www.example.com,,,,,,,,,,,Title,Description\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "4,,,,Licence,,,id,,,page(id),,,,develop,,,,,Licence,\r\n"
        "5,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
        "6,,,,,title,string,,,,,,,2,develop,,open,dct:title,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "7,,,,Catalog,,,id,,,,,,,develop,,,,,Catalog,\r\n"
        "8,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
    )

    if use_version:
        metadata_version = VersionFactory(dataset=structure.dataset)
        import_structure(structure, metadata_version)
        resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, metadata_version.pk]))
    else:
        import_structure(structure)
        resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))

    assert resp.text == expected_output


@pytest.mark.django_db
@pytest.mark.parametrize("use_version", [False, True])
@pytest.mark.xfail(strict=True, reason="Spinta writer drops golden blank rows (task 54, section 2)")
def test_structure_export__base_model(app: DjangoTestApp, use_version):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
        "3,,resource,,,,,,http://www.example.com,,,,,,,,,Title,Description\n"
        "4,,,,Base,,,,,,,,,,,,,,\n"
        "5,,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifikatorius,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "6,,,Base,,,,,,,,,,,,,,,\n"
        "7,,,,Catalog,,,,,,,,,,,,,,\n"
        "8,,,,,title,string,,,,,2,,,open,dct:title,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()

    expected_output = (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        "2,,,,,,prefix,dct,,,,,,,,,,http://purl.org/dc/terms/,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,resource,,,,,,http://www.example.com,,,,,,,,,,,Title,Description\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "4,,,,Base,,,,,,,,,,develop,,,,,,\r\n"
        "5,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "6,,,Base,,,,,,,,,,,,,,,,,\r\n"
        "7,,,,Catalog,,,,,,,,,,develop,,,,,,\r\n"
        "8,,,,,title,string,,,,,,,2,develop,,open,dct:title,,,\r\n"
    )

    if use_version:
        metadata_version = VersionFactory(dataset=structure.dataset)
        import_structure(structure, metadata_version)
        resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, metadata_version.pk]))
    else:
        import_structure(structure)
        resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))

    assert resp.text == expected_output


@pytest.mark.django_db
@pytest.mark.parametrize("use_version", [False, True])
@pytest.mark.xfail(strict=True, reason="Spinta writer drops golden blank rows (task 54, section 2)")
def test_structure_export__property_ref(app: DjangoTestApp, use_version):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
        "3,,resource,,,,,,http://www.example.com,,,,,,,,,Title,Description\n"
        "4,,,,Country,,,,,,,,,,,,,,\n"
        "5,,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifikatorius,\n"
        "6,,,,,title,string,,,,,5,,,open,dct:title,,,\n"
        "7,,,,,continent,ref,Continent[id],,,,5,,,open,dct:continent,,,\n"
        "8,,,,Continent,,,,,,,,,,,,,,\n"
        "9,,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifikatorius,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()

    expected_output = (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        "2,,,,,,prefix,dct,,,,,,,,,,http://purl.org/dc/terms/,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,resource,,,,,,http://www.example.com,,,,,,,,,,,Title,Description\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "4,,,,Country,,,,,,,,,,develop,,,,,,\r\n"
        "5,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
        "6,,,,,title,string,,,,,,,5,develop,,open,dct:title,,,\r\n"
        "7,,,,,continent,ref,Continent[id],,,,,,5,develop,,open,dct:continent,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "8,,,,Continent,,,,,,,,,,develop,,,,,,\r\n"
        "9,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
    )

    if use_version:
        metadata_version = VersionFactory(dataset=structure.dataset)
        import_structure(structure, metadata_version)
        resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, metadata_version.pk]))
    else:
        import_structure(structure)
        resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))

    assert resp.text == expected_output


@pytest.mark.django_db
@pytest.mark.parametrize("use_version", [False, True])
@pytest.mark.xfail(strict=True, reason="Spinta copy downgrades an unresolved ref to object (task 54, section 5)")
def test_structure_export__model_ref(app: DjangoTestApp, use_version):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
        "3,,resource,,,,,,http://www.example.com,,,,,,,,,Title,Description\n"
        '4,,,,Country,,,"id, title",,,,,,,,,,,\n'
        "5,,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifikatorius,\n"
        "6,,,,,title,string,,,,,5,,,open,dct:title,,,\n"
        "7,,,,,continent,ref,Continent,,,,5,,,open,dct:continent,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()

    expected_output = (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        "2,,,,,,prefix,dct,,,,,,,,,,http://purl.org/dc/terms/,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,resource,,,,,,http://www.example.com,,,,,,,,,,,Title,Description\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        '4,,,,Country,,,"id, title",,,,,,,develop,,,,,,\r\n'
        "5,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
        "6,,,,,title,string,,,,,,,5,develop,,open,dct:title,,,\r\n"
        "7,,,,,continent,ref,Continent,,,,,,5,develop,,open,dct:continent,,,\r\n"
    )

    if use_version:
        metadata_version = VersionFactory(dataset=structure.dataset)
        import_structure(structure, metadata_version)
        resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, metadata_version.pk]))
    else:
        import_structure(structure)
        resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))

    assert resp.text == expected_output


@pytest.mark.django_db
@pytest.mark.xfail(strict=True, reason="Spinta writer drops golden blank rows (task 54, section 2)")
def test_structure_export__comments(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
        "3,,resource,,,,,,http://www.example.com,,,,,,,,,Title,Description\n"
        "4,,,,Country,,,,,,,,,,,,,,\n"
        "5,,,,,,comment,type,,,,,,,open,,,Model comment,\n"
        "6,,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifikatorius,\n"
        "7,,,,,,comment,type,,,,,,,open,,,Property comment,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    import_structure(structure)

    resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))
    assert resp.text == (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        "2,,,,,,prefix,dct,,,,,,,,,,http://purl.org/dc/terms/,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,resource,,,,,,http://www.example.com,,,,,,,,,,,Title,Description\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "4,,,,Country,,,,,,,,,,develop,,,,,,\r\n"
        "5,,,,,,comment,type,,,,,,,develop,,open,,,Model comment,\r\n"
        "6,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
        "7,,,,,,comment,type,,,,,,,develop,,open,,,Property comment,\r\n"
    )


@pytest.mark.django_db
@pytest.mark.parametrize("use_version", [False, True])
@pytest.mark.xfail(strict=True, reason="Spinta rejects the input, export answers 409 (task 54, section 4)")
def test_structure_export__enums(app: DjangoTestApp, use_version):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
        "3,,,,,,enum,Size,,SMALL,,,,,,,,,,\n"
        "4,,,,,,,,,MEDIUM,,,,,,,,,\n"
        "5,,,,,,,,,BIG,,,,,,,,,\n"
        "6,,resource,,,,,,http://www.example.com,,,,,,,,,Title,Description\n"
        "7,,,,City,,,,,,,,,,,,,,\n"
        "8,,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifikatorius,\n"
        "9,,,,,size,Size,,,,,5,,,open,dct:size,,,\n"
        "10,,,,,type,string,,,,,5,,,open,dct:type,,,\n"
        "11,,,,,,enum,,,'''CREATED''',,,,,,,,,\n"
        "12,,,,,,,,,'''MODIFIED''',,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()

    expected_output = (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        "2,,,,,,prefix,dct,,,,,,,,,,http://purl.org/dc/terms/,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,,,,,enum,Size,,,SMALL,,,,develop,,,,,,\r\n"
        "4,,,,,,,,,,MEDIUM,,,,develop,,,,,,\r\n"
        "5,,,,,,,,,,BIG,,,,develop,,,,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "6,,resource,,,,,,http://www.example.com,,,,,,,,,,,Title,Description\r\n"
        "7,,,,City,,,,,,,,,,develop,,,,,,\r\n"
        "8,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
        "9,,,,,size,Size,,,,,,,5,develop,,open,dct:size,,,\r\n"
        "10,,,,,type,string,,,,,,,5,develop,,open,dct:type,,,\r\n"
        "11,,,,,,enum,,,,'''CREATED''',,,,develop,,,,,,\r\n"
        "12,,,,,,,,,,'''MODIFIED''',,,,develop,,,,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
    )

    if use_version:
        metadata_version = VersionFactory(dataset=structure.dataset)
        import_structure(structure, metadata_version)
        resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, metadata_version.pk]))
    else:
        import_structure(structure)
        resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))

    assert resp.text == expected_output


@pytest.mark.django_db
@pytest.mark.parametrize("use_version", [False, True])
@pytest.mark.xfail(strict=True, reason="Spinta rejects the input, export answers 409 (task 54, section 4)")
def test_structure_export__params(app: DjangoTestApp, use_version):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
        "3,,,,,,param,country,,lt,,,,,,,,,\n"
        "4,,,,,,,,,lv,,,,,,,,,\n"
        "5,,,,,,,,,ee,,,,,,,,,\n"
        "6,,resource,,,,,,http://www.example.com,,,,,,,,,Title,Description\n"
        "7,,,,City,,,,,,,,,,,,,,\n"
        "8,,,,,,param,type,,created,,,,,,,,,\n"
        "9,,,,,,,,,modified,,,,,,,,,\n"
        "10,,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifikatorius,\n"
        "11,,,,,type,string,,,,,5,,,open,dct:type,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()

    expected_output = (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        "2,,,,,,prefix,dct,,,,,,,,,,http://purl.org/dc/terms/,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,,,,,param,country,,,lt,,,,develop,,,,,,\r\n"
        "4,,,,,,,,,,lv,,,,develop,,,,,,\r\n"
        "5,,,,,,,,,,ee,,,,develop,,,,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "6,,resource,,,,,,http://www.example.com,,,,,,,,,,,Title,Description\r\n"
        "7,,,,City,,,,,,,,,,develop,,,,,,\r\n"
        "8,,,,,,param,type,,,created,,,,develop,,,,,,\r\n"
        "9,,,,,,,,,,modified,,,,develop,,,,,,\r\n"
        "10,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
        "11,,,,,type,string,,,,,,,5,develop,,open,dct:type,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
    )

    if use_version:
        metadata_version = VersionFactory(dataset=structure.dataset)
        import_structure(structure, metadata_version)
        resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, metadata_version.pk]))
    else:
        import_structure(structure)
        resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))

    assert resp.text == expected_output


@pytest.mark.django_db
def test_import_structure_with_wrong_datasets_name(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp/ššš,,,,,,,,,,,,,,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp/ššš")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    before = Metadata.objects.filter(
        dataset=structure.dataset, content_type=ContentType.objects.get_for_model(Dataset)
    ).count()
    metadata_version = create_structure_objects(structure)
    metadata = Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(Dataset),
        metadata_version=metadata_version,
    )
    assert metadata.count() == before
    comments = Comment.objects.filter(content_type=ContentType.objects.get_for_model(structure), object_id=structure.pk)
    assert comments.count() == 1
    assert "kodiniame pavadinime gali būti naudojamos tik lotyniškos raidės." in comments[0].body


@pytest.mark.django_db
def test_import_structure_with_errors_preserves_draft_metadata(app: DjangoTestApp):
    valid_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=valid_manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    initial_version = create_structure_objects(structure)

    ct = ContentType.objects.get_for_model(Dataset)
    assert Metadata.objects.filter(
        content_type=ct,
        object_id=structure.dataset.pk,
        metadata_version=initial_version,
    ).exists()

    broken_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",very,broken,manifest,broken,,,,,,,,,,,,,,\n"
    )
    broken_structure = DatasetStructureFactory(
        dataset=structure.dataset,
        file=FilerFileFactory(file=FileField(filename="file.csv", data=broken_manifest)),
    )
    broken_structure.dataset.current_structure = broken_structure
    broken_structure.dataset.save()
    create_structure_objects(broken_structure)

    assert Metadata.objects.filter(
        content_type=ct,
        object_id=structure.dataset.pk,
        metadata_version=initial_version,
    ).exists()

    comments = Comment.objects.filter(
        content_type=ContentType.objects.get_for_model(broken_structure),
        object_id=broken_structure.pk,
    )
    assert comments.count() == 1
    assert "Pirmas modelio kodinio pavadinimo simbolis turi būti didžioji raidė" in comments[0].body


@pytest.mark.django_db
def test_structure_resource__resource_title(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        "1,,resource,,,,,,http://www.example.com,,,,,,,,Test resource,,\n"
        "2,,,,City,,,,,,,,,,,,,,\n"
        "3,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "4,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "5,,,,Country,,,,,,,,,,,,,,\n"
        "6,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    distribution = DatasetDistribution.objects.first()
    assert distribution.title == "Test resource"


@pytest.mark.django_db
def test_structure_with_resource__dataset_title(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,Test dataset,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        "1,,resource,,,,,,http://www.example.com,,,,,,,,,,\n"
        "2,,,,City,,,,,,,,,,,,,,\n"
        "3,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "4,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "5,,,,Country,,,,,,,,,,,,,,\n"
        "6,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    distribution = DatasetDistribution.objects.first()
    assert distribution.title == "Test dataset"


@pytest.mark.django_db
def test_structure_with_resource__no_title(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        "1,,resource,,,,,,http://www.example.com,,,,,,,,,,\n"
        "2,,,,City,,,,,,,,,,,,,,\n"
        "3,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "4,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "5,,,,Country,,,,,,,,,,,,,,\n"
        "6,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    distribution = DatasetDistribution.objects.first()
    assert distribution.title == "resource"


@pytest.mark.django_db
def test_structure_without_resource__dataset_title(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,Test dataset,,\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "1,,,,City,,,,,,,,,,,,,,\n"
        "2,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        "3,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        "4,,,,Country,,,,,,,,,,,,,,\n"
        "5,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    assert DatasetDistribution.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.xfail(strict=True, reason="Spinta rejects the input, export answers 409 (task 54, section 4)")
def test_structure_export_after_changing_model_name(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,dataset/org/test/test_dataset,,,,,,,,,,,,,,,,,\n"
        "2,,resource1,,,,,,http://www.example.com,,,,,,,,,Title,Description\n"
        "3,,,,Model,,,id,,,,,,,,,,,\n"
        "4,,,,,id,integer,,,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "5,,,Model,,,,,,,,,,,,,,,\n"
        "6,,,,Country,,,id,,,,,,,,,,,\n"
        "7,,,,,id,int,,,,,,,,,,,,\n"
        "8,,,,,code,string,,,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        ",,,/,,,,,,,,,,,,,,,\n"
        "9,,,,City,,,id,,,,,,,,,,,\n"
        "10,,,,,id,int,,,,,,,,,,,,\n"
        "11,,,,,country,ref,Country,code,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            title="Title",
            description="Description",
            metadata="dataset/org/test/test_dataset",
            organization=OrganizationFactory(whitelisted_names=["dataset/org/test/"]),
        ),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)

    model = Model.objects.get(dataset=structure.dataset, metadata__name="dataset/org/test/test_dataset/Model")
    form = app.get(reverse("model-update", args=[structure.dataset.pk, version.pk, model.name])).forms["model-form"]
    form["name"] = "Modelis"
    resp = form.submit()
    assert resp.url == model.get_absolute_url()
    assert metadata_of(model).first().name == "dataset/org/test/test_dataset/Modelis"
    assert model.ref_model_base.count() == 1
    assert metadata_of(model.ref_model_base.first()).first().name == "dataset/org/test/test_dataset/Modelis"

    model = Model.objects.get(dataset=structure.dataset, metadata__name="dataset/org/test/test_dataset/Country")
    form = app.get(reverse("model-update", args=[structure.dataset.pk, version.pk, model.name])).forms["model-form"]
    form["name"] = "Salis"
    resp = form.submit()
    assert resp.url == model.get_absolute_url()
    assert metadata_of(model).first().name == "dataset/org/test/test_dataset/Salis"
    assert model.ref_model_properties.count() == 1
    assert metadata_of(model.ref_model_properties.first()).first().ref == "dataset/org/test/test_dataset/Salis"

    build_manifest(version)  # the post-processing job runs after the change (spec 6.5)
    resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))
    assert resp.text == (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,dataset/org/test/test_dataset,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        "2,,resource1,,,,,,http://www.example.com,,,,,,,,,,,Title,Description\r\n"
        "3,,,,Modelis,,,id,,,,,,,develop,,,,,,\r\n"
        "4,,,,,id,integer,,,,,,,,develop,,,,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "5,,,Modelis,,,,,,,,,,,,,,,,,\r\n"
        "6,,,,Salis,,,id,,,,,,,develop,,,,,,\r\n"
        "7,,,,,id,int,,,,,,,,develop,,,,,,\r\n"
        "8,,,,,code,string,,,,,,,,develop,,,,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        ",,,/,,,,,,,,,,,,,,,,,\r\n"
        "9,,,,City,,,id,,,,,,,develop,,,,,,\r\n"
        "10,,,,,id,int,,,,,,,,develop,,,,,,\r\n"
        "11,,,,,country,ref,Salis,code,,,,,,develop,,,,,,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
    )


@pytest.mark.django_db
def test_structure_export_after_changing_dataset_title_and_description(app: DjangoTestApp):
    representative = ViispRepresentativeFactory()
    user = representative.user
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,prepare,level,status,visibility,access,uri,eli,title,description\n"
        "1,dataset/org/test/test_dataset,,,,,,,,,,,,,,,,Title,Description\n"
    )
    dataset = DatasetFactory(metadata="dataset/org/test/test_dataset")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )

    structure.dataset.current_structure = structure
    structure.dataset.organization = representative.content_object
    structure.dataset.save()
    WhitelistedCodeNameFactory(organization=representative.content_object, code_name="dataset/org/test/")
    version = import_structure(structure, metadata_of(structure.dataset).first().metadata_version)

    metadata_pks = set(metadata_of(structure.dataset).values_list("pk", flat=True))
    form = app.get(reverse("dataset-change", kwargs={"pk": structure.dataset.pk})).forms["dataset-form"]
    form["title"] = "Edited title"
    form["description"] = "Edited description"
    form["name"] = structure.dataset.organization.name + "edited_dataset"
    resp = form.submit()
    assert resp.url == reverse("dataset-detail", kwargs={"pk": structure.dataset.pk})
    assert set(metadata_of(structure.dataset).values_list("pk", flat=True)) == metadata_pks

    build_manifest(version)  # the post-processing job runs after the change (spec 6.5)
    resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))
    assert resp.text == (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        f"1,{structure.dataset.organization.name + 'edited_dataset'},,,,,,,,,,,,,,,,,,Edited title,Edited description\r\n"
    )


@pytest.mark.django_db
def test_structure_export_after_changing_distribution_title_and_description(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,dataset/gov/test/test_dataset,,,,,,,,,,,,,,,,Dataset,Dataset description\n"
        "2,,test_resource,,,,,,https://example.com,,,,,,,,,Resource,Resource description\n"
        "3,,,,Model,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            title="Dataset",
            description="Dataset description",
            metadata="dataset/gov/test/test_dataset",
            organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
        ),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)
    dist_format = FileFormat()

    distribution = DatasetDistribution.objects.first()
    form = app.get(
        reverse("resource-change", kwargs={"pk": distribution.pk, "version_id": distribution.metadata_version.pk})
    ).forms["resource-form"]
    form["title"] = "Edited title"
    form["description"] = "Edited description"
    form["format"] = dist_format.pk
    resp = form.submit()
    assert resp.url == reverse(
        "resource-detail", args=[structure.dataset.pk, distribution.metadata_version.pk, distribution.pk]
    )
    assert metadata_of(distribution).count() == 0
    element = resource_element(distribution.metadata_version, distribution.element_uuid)
    assert element.safe_translation_getter("title", any_language=True) == "Edited title"
    assert element.safe_translation_getter("description", any_language=True) == "Edited description"

    build_manifest(version)  # the post-processing job runs after the change (spec 6.5)
    resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, version.pk]))
    assert resp.text == (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,dataset/gov/test/test_dataset,,,,,,,,,,,,,,,,,,Dataset,Dataset description\r\n"
        "2,,test_resource,,,,,,https://example.com,,,,,,,,,,,Edited title,Edited description\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,,,Model,,,,,,,,,,develop,,,,,,\r\n"
    )


@pytest.mark.django_db
def test_structure_export_after_changing_distribution_level(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,dataset/gov/test/test_dataset,,,,,,,,,,,,,,,,Dataset,Dataset description\n"
        "2,,test_resource,,,,,,https://example.com,,,,,,,,,Resource,Resource description\n"
        "3,,,,Model,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            title="Dataset",
            description="Dataset description",
            metadata="dataset/gov/test/test_dataset",
            organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
        ),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)
    dist_format = FileFormat()

    distribution = DatasetDistribution.objects.first()
    form = app.get(
        reverse("resource-change", kwargs={"pk": distribution.pk, "version_id": distribution.metadata_version.pk})
    ).forms["resource-form"]
    form["level"] = 2
    form["format"] = dist_format.pk
    resp = form.submit()
    assert resp.url == reverse(
        "resource-detail", args=[structure.dataset.pk, distribution.metadata_version.pk, distribution.pk]
    )
    assert metadata_of(distribution).count() == 0
    assert resource_element(distribution.metadata_version, distribution.element_uuid).level_given == 2

    build_manifest(version)  # the post-processing job runs after the change (spec 6.5)
    resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, version.pk]))
    assert resp.text == (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,dataset/gov/test/test_dataset,,,,,,,,,,,,,,,,,,Dataset,Dataset description\r\n"
        "2,,test_resource,,,,,,https://example.com,,,,,2,,,,,,Resource,Resource description\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,,,Model,,,,,,,,,,develop,,,,,,\r\n"
    )


@pytest.mark.django_db
def test_structure_export__visibility_row(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,dataset/gov/test/example,,,,,,,,,,,,,,,,,\n"
        "2,,resource,,,,xml,,resource.xml,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "3,,,,Pavadinimas,,,id,,,,4,,package,protected,,,Pavadinimas,\n"
        "4,,,,,id,integer,,,,,4,,package,protected,,,ID,\n"
        "5,,,,,class,integer,,,,,4,,package,protected,,,class,\n"
        "6,,,,,,enum,,1,1,,4,,package,protected,,,Class One,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            title="Pavadinimas",
            description="Aprašymas",
            metadata="dataset/gov/test/example",
            organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
        ),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    import_structure(structure, metadata_of(structure.dataset).first().metadata_version)

    resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))
    assert resp.text == (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,dataset/gov/test/example,,,,,,,,,,,,,,,,,,Pavadinimas,Aprašymas\r\n"
        "2,,resource,,,,xml,,resource.xml,,,,,,,,,,,resource,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,,,Pavadinimas,,,id,,,,,,4,develop,package,protected,,,Pavadinimas,\r\n"
        "4,,,,,id,integer,,,,,,,4,develop,package,protected,,,ID,\r\n"
        "5,,,,,class,integer,,,,,,,4,develop,package,protected,,,class,\r\n"
        "6,,,,,,enum,,1,,1,,,4,develop,package,protected,,,Class One,\r\n"
    )


@pytest.mark.django_db
def test_structure_export__eli_row(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,dataset/gov/test/example,,,,,,,,,,,,,,,,,\n"
        "2,,resource,,,,xml,,resource.xml,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "3,,,,Pavadinimas,,,id,,,,4,,,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.1,Pavadinimas,\n"
        "4,,,,,id,integer,,,,,4,,,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.2,ID,\n"
        "5,,,,,class,integer,,,,,4,,,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.3,class,\n"
        "6,,,,,,enum,,1,1,,4,,,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.3.1,Class One,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            title="Pavadinimas",
            description="Aprašymas",
            metadata="dataset/gov/test/example",
            organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
        ),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    import_structure(structure, metadata_of(structure.dataset).first().metadata_version)

    resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))
    assert resp.text == (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,dataset/gov/test/example,,,,,,,,,,,,,,,,,,Pavadinimas,Aprašymas\r\n"
        "2,,resource,,,,xml,,resource.xml,,,,,,,,,,,resource,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,,,Pavadinimas,,,id,,,,,,4,develop,,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.1,Pavadinimas,\r\n"
        "4,,,,,id,integer,,,,,,,4,develop,,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.2,ID,\r\n"
        "5,,,,,class,integer,,,,,,,4,develop,,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.3,class,\r\n"
        "6,,,,,,enum,,1,,1,,,4,develop,,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.3.1,Class One,\r\n"
    )


@pytest.mark.django_db
def test_structure_export__status_row(app: DjangoTestApp, setup_default_status_data):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,dataset/gov/test/example,,,,,,,,,,,,,,,,,\n"
        "2,,resource,,,,xml,,resource.xml,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "3,,,,Pavadinimas,,,id,,,,4,completed,,protected,,,Pavadinimas,\n"
        "4,,,,,id,integer,,,,,4,withdrawn,,protected,,,ID,\n"
        "5,,,,,class,integer,,,,,4,deprecated,,protected,,,class,\n"
        "6,,,,,,enum,,1,1,,4,discont,,protected,,,Class One,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            title="Pavadinimas",
            description="Aprašymas",
            metadata="dataset/gov/test/example",
            organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
        ),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    import_structure(structure, metadata_of(structure.dataset).first().metadata_version)

    resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))
    assert resp.text == (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,dataset/gov/test/example,,,,,,,,,,,,,,,,,,Pavadinimas,Aprašymas\r\n"
        "2,,resource,,,,xml,,resource.xml,,,,,,,,,,,resource,\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "3,,,,Pavadinimas,,,id,,,,,,4,completed,,protected,,,Pavadinimas,\r\n"
        "4,,,,,id,integer,,,,,,,4,withdrawn,,protected,,,ID,\r\n"
        "5,,,,,class,integer,,,,,,,4,deprecated,,protected,,,class,\r\n"
        "6,,,,,,enum,,1,,1,,,4,discont,,protected,,,Class One,\r\n"
    )


@pytest.mark.django_db
def test_structure_models_props_and_enums_with_visibility_status_eli(app: DjangoTestApp, setup_default_status_data):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,dataset/gov/test/example,,,,,,,,,,,,,,,,,\n"
        "2,,resource,,,,xml,,resource.xml,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "3,,,,Pavadinimas,,,id,,,4,completed,package,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.1,Pavadinimas,,\n"
        "4,,,,,id,integer,,,,4,completed,package,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.2,ID,,\n"
        "5,,,,,class,integer,,,,4,discont,protected,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.3,class,,\n"
        "6,,,,,,enum,,1,1,4,deprecated,protected,protected,,https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.3.1,Class One,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
            metadata="dataset/gov/test/example",
        ),
    )

    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    models = Model.objects.all()
    assert models.count() == 1
    assert models[0].dataset == structure.dataset
    version = models[0].metadata_version
    assert [(row.visibility, row.status, row.eli) for row in _model_or_property_rows(version, ModelElement)] == [
        ("package", "completed", "https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.1")
    ]

    props = Property.objects.filter(model=models[0])
    assert props.count() == 2
    assert set(
        (row.visibility, row.status, row.eli)
        for row in _model_or_property_rows(version, PropertyElement)
        if row.model_uuid == models[0].element_uuid
    ) == {
        ("package", "completed", "https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.2"),
        ("protected", "discont", "https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.3"),
    }

    prop = Property.objects.get(element_uuid="5")
    prop_enum = Enum.objects.filter(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk)

    assert prop_enum.count() == 1
    assert [
        (element.eli, element.visibility, element.status)
        for element in _enum_item_elements(prop_enum[0].enumitem_set.all())
    ] == [
        ("https://e-seimas.lrs.lt/portal/legalAct/lt/TAD/TAIS.296815/asr#11.3.1", "protected", "deprecated"),
    ]


@pytest.mark.django_db
def test_structure_with_property_level_higher_then_model(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,dataset/gov/test/example,,,,,,,,,,,,,,,,,\n"
        "2,,resource,,,,xml,,resource.xml,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "3,,,,Pavadinimas,,,id,,,4,,package,protected,,,Pavadinimas,,\n"
        "4,,,,,id,integer,,,,4,,public,protected,,,ID,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
            metadata="dataset/gov/test/example",
        ),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    model = Model.objects.get(element_uuid="3")
    prop = Property.objects.get(element_uuid="4")
    assert prop.visibility == model.visibility


@pytest.mark.django_db
def test_structure_with_enum_level_higher_then_property(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,dataset/gov/test/example,,,,,,,,,,,,,,,,,\n"
        "2,,resource,,,,xml,,resource.xml,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "3,,,,Pavadinimas,,,id,,,4,,package,protected,,,Pavadinimas,,\n"
        "4,,,,,id,integer,,,,4,,package,protected,,,ID,,\n"
        "5,,,,,class,integer,,,,4,,package,protected,,,class,,\n"
        "6,,,,,,enum,,1,1,4,,public,protected,,,Class One,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
            metadata="dataset/gov/test/example",
        ),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    model = Model.objects.get(element_uuid="3")
    property = Property.objects.get(element_uuid="5")
    property_enum = Enum.objects.get(content_type=ContentType.objects.get_for_model(Property), object_id=property.pk)

    enum_item_visibility = _item_values(property_enum.enumitem_set.all(), "visibility")[0]

    assert visibility_level(enum_item_visibility) == property.visibility
    assert visibility_level(enum_item_visibility) == model.visibility


@pytest.mark.django_db
def test_structure_with_enum_level_higher_then_model(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,dataset/gov/test/example,,,,,,,,,,,,,,,,,\n"
        "2,,resource,,,,xml,,resource.xml,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "3,,,,Pavadinimas,,,id,,,4,,package,protected,,,Pavadinimas,,\n"
        "4,,,,,id,integer,,,,4,,package,protected,,,ID,,\n"
        "5,,,,,class,integer,,,,4,,,protected,,,class,,\n"
        "6,,,,,,enum,,1,1,4,,public,protected,,,Class One,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(
            organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
            metadata="dataset/gov/test/example",
        ),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)
    model = Model.objects.get(element_uuid="3")
    property = Property.objects.get(element_uuid="5")
    property_enum = Enum.objects.get(content_type=ContentType.objects.get_for_model(Property), object_id=property.pk)

    enum_item_visibility = _item_values(property_enum.enumitem_set.all(), "visibility")[0]
    assert visibility_level(enum_item_visibility) == model.visibility


@pytest.mark.django_db
def test_structure_with_origin_source_type_headers(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,level,status,visibility,access,uri,eli,title,description,count\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    metadata_version = create_structure_objects(structure)
    metadata = Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(Dataset),
        metadata_version=metadata_version,
    )
    assert metadata.count() == 1
    assert sorted(list(metadata.values_list("name", flat=True))) == [
        "datasets/gov/ivpk/adp",
    ]
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR).count() == 0


def _base_named(name: str) -> Base:
    """The legacy base whose element name is `name` (spec 6.9, D-074)."""
    [base] = [base for base in Base.objects.all() if str(base) == name]
    return base


class TestStructureBaseModels:
    @pytest.mark.django_db
    def test_structure_base_and_model_defined_in_file(self, app: DjangoTestApp):
        """Model for Base is defined in the same file."""
        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            ",dataset/gov/test/example,,,,,,,,,,,,,,,,\n"
            ",,,,Animal,,,,,,0,completed,public,,,,,\n"
            ",,,,,id,string,,source_animal_id,,4,completed,package,protected,,,,\n"
            ",,,Animal,,,,,,,1,completed,public,,,,,\n"
            ",,,,Dog,,,,,,0,completed,public,,,,,\n"
            ",,,,,action,string,,source_dog_action,,4,completed,package,protected,,,,\n"
            ",,,/,,,,,,,,,,,,,,\n"
        )
        structure = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
            dataset=DatasetFactory(
                organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
                metadata="dataset/gov/test/example",
            ),
        )
        structure.dataset.current_structure = structure
        structure.dataset.save()
        create_structure_objects(structure)

        assert Base.objects.count() == 1
        base_object = _base_named("dataset/gov/test/example/Animal")
        assert Base.objects.first().model.name == "Animal"
        assert Model.objects.count() == 2
        assert _model_named("dataset/gov/test/example/Animal")
        assert _model_named("dataset/gov/test/example/Dog").base == base_object

    @pytest.mark.django_db
    def test_structure_two_imports_first_model_secondly_reference_the_model_as_base(self, app: DjangoTestApp):
        """Two imports: First one imports a manifest with a model. Second, uses the model as a base.

        In this case, the model that was imported with the first file must be in a released version.
        """
        manifest_with_model_definition = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            ",dataset/gov/test/example,,,,,,,,,,,,,,,,\n"
            ",,,,Animal,,,,,,0,completed,public,,,,,\n"
            ",,,,,id,string,,source_animal_id,,4,completed,package,protected,,,,\n"
        )
        structure_model = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest_with_model_definition)),
            dataset=DatasetFactory(
                organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
                metadata="dataset/gov/test/example",
            ),
        )
        structure_model.dataset.current_structure = structure_model
        structure_model.dataset.save()
        version = create_structure_objects(structure_model)
        version.draft = False
        version.status = VersionStatus.PRE_RELEASE
        version.major, version.minor, version.patch = 1, 0, 0
        version.save()

        manifest_with_base_reference = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            ",dataset/org/test/example2,,,,,,,,,,,,,,,,\n"
            ",,,dataset/gov/test/example/Animal,,,,,,,1,completed,public,,,,,\n"
            ",,,,Dog,,,,,,0,completed,public,,,,,\n"
            ",,,,,action,string,,source_dog_action,,4,completed,package,protected,,,,\n"
            ",,,/,,,,,,,,,,,,,,\n"
        )
        structure_base = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file2.csv", data=manifest_with_base_reference)),
            dataset=DatasetFactory(
                organization=OrganizationFactory(whitelisted_names=["dataset/org/test/"]),
                metadata="dataset/org/test/example2",
            ),
        )
        structure_base.dataset.current_structure = structure_base
        structure_base.dataset.save()
        create_structure_objects(structure_base)

        assert Model.objects.count() == 2
        animal_model = _model_named("dataset/gov/test/example/Animal")
        dog_model = _model_named("dataset/org/test/example2/Dog")

        assert Base.objects.count() == 1
        base_object = _base_named("dataset/gov/test/example/Animal")

        assert base_object.model == animal_model
        assert dog_model.base == base_object

    @pytest.mark.django_db
    def test_structure_two_imports_first_model_secondly_reference_the_model_as_base_model_not_released(
        self, app: DjangoTestApp
    ):
        manifest_with_model_definition = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            ",dataset/gov/test/example,,,,,,,,,,,,,,,,\n"
            ",,,,Animal,,,,,,0,completed,public,,,,,\n"
            ",,,,,id,string,,source_animal_id,,4,completed,package,protected,,,,\n"
        )
        structure_model = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest_with_model_definition)),
            dataset=DatasetFactory(
                organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
                metadata="dataset/gov/test/example",
            ),
        )
        structure_model.dataset.current_structure = structure_model
        structure_model.dataset.save()
        version = create_structure_objects(structure_model)
        version.status = VersionStatus.DRAFT
        version.save()

        manifest_with_base_reference = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            ",dataset/org/test/example2,,,,,,,,,,,,,,,,\n"
            ",,,dataset/gov/test/example/Animal,,,,,,,1,completed,public,,,,,\n"
            ",,,,Dog,,,,,,0,completed,public,,,,,\n"
            ",,,,,action,string,,source_dog_action,,4,completed,package,protected,,,,\n"
            ",,,/,,,,,,,,,,,,,,\n"
        )
        structure_base = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file2.csv", data=manifest_with_base_reference)),
            dataset=DatasetFactory(
                organization=OrganizationFactory(whitelisted_names=["dataset/org/test/"]),
                metadata="dataset/org/test/example2",
            ),
        )
        structure_base.dataset.current_structure = structure_base
        structure_base.dataset.save()
        create_structure_objects(structure_base)

        assert Base.objects.count() == 0
        assert Model.objects.count() == 2
        assert _model_named("dataset/org/test/example2/Dog").base is None

        error_comment = Comment.objects.get(content_type=ContentType.objects.get_for_model(Model))
        assert error_comment.type == Comment.STRUCTURE_ERROR
        assert error_comment.body == (
            "Nepavyko susieti bazinio modelio „dataset/gov/test/example/Animal“. "
            "Įsitikinkite, kad jis egzistuoja ir turi patvirtintą (stabilią) versiją."
        )

    @pytest.mark.django_db
    def test_structure_base_defined_but_model_does_not_exist(self, app: DjangoTestApp):
        """No model exists for the defined Base"""
        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            ",dataset/gov/test/example,,,,,,,,,,,,,,,,\n"
            ",,,Animal,,,,,,,1,completed,public,,,,,\n"
            ",,,,Dog,,,,,,0,completed,public,,,,,\n"
            ",,,,,action,string,,source_dog_action,,4,completed,package,protected,,,,\n"
            ",,,/,,,,,,,,,,,,,,\n"
        )

        structure = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
            dataset=DatasetFactory(
                organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
                metadata="dataset/gov/test/example",
            ),
        )
        structure.dataset.current_structure = structure
        structure.dataset.save()
        create_structure_objects(structure)

        assert Base.objects.count() == 0  # No model to link with - no base is created.
        assert Model.objects.count() == 1
        assert _model_named("dataset/gov/test/example/Dog").base is None

        error_comment = Comment.objects.get(content_type=ContentType.objects.get_for_model(Model))
        assert error_comment.type == Comment.STRUCTURE_ERROR
        assert error_comment.body == (
            "Nepavyko susieti bazinio modelio „dataset/gov/test/example/Animal“. "
            "Įsitikinkite, kad jis egzistuoja ir turi patvirtintą (stabilią) versiją."
        )


class TestStructureComments:
    @pytest.mark.django_db
    def test_structure_comments_are_created(self, app: DjangoTestApp):
        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            ",dataset/gov/test/dataset,,,,,,,,,,,,,,,,\n"
            ",,,,Animal,,,,source_animal_model,,,,,,,,,\n"
            ',,,,,,comment,model,,"update(model: ""Animal/:part"")",2,completed,protected,open,https://github.com/example/issues/1,,,\n'
            ",,,,,id,string,,source_animal_id,,4,,,,,,,\n"
            ",,,Animal,,,,,,,,,,,,,,\n"
            ',,,,,,comment,model,,"update(model: ""Animal"")",2,completed,protected,open,https://github.com/example/issues/2,,,\n'
            ",,,,Dog,,,,,,,,,,,,,\n"
            ",,,,,action,string,,source_dog_action,,4,,,,,,,\n"
        )

        structure = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
            dataset=DatasetFactory(
                organization=OrganizationFactory(whitelisted_names=["dataset/gov/test/"]),
                metadata="dataset/gov/test/dataset",
            ),
        )
        structure.dataset.current_structure = structure
        structure.dataset.save()

        create_structure_objects(structure)

        # Comments created for model.
        comment_model = Comment.objects.get(content_type=ContentType.objects.get_for_model(Model))
        assert comment_model.prepare == 'update(model: "Animal/:part")'
        assert comment_model.uri == "https://github.com/example/issues/1"

        # Comments created for base.
        comment_base = Comment.objects.get(content_type=ContentType.objects.get_for_model(Base))
        assert comment_base.prepare == 'update(model: "Animal")'
        assert comment_base.uri == "https://github.com/example/issues/2"


def test_structure_boolean_enums(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,\n"
        "2,,,,Approver,,,,,,1,,,,,,,\n"
        "3,,,,,is_active,boolean,,IsActive/text(),,,,,4,,,,,,,\n"
        "4,,,,,,enum,,True,true,,,,,,,,,,,\n"
        "5,,,,,,,,False,false,,,,,,,,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/dataset")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()

    create_structure_objects(structure)

    assert Comment.objects.filter(content_type=ContentType.objects.get_for_model(Property)).count() == 0

    assert Enum.objects.count() == 1
    enum = Enum.objects.first()
    enum_items = enum.enumitem_set.all()
    assert enum_items.count() == 2
    assert _item_values(enum_items, "prepare") == ["true", "false"]


def test_structure_boolean_enums_invalid_source(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,\n"
        "2,,,,Approver,,,,,,1,,,,,,,\n"
        "3,,,,,is_active,boolean,,IsActive/text(),,,,,4,,,,,,,\n"
        "4,,,,,,enum,,True,True,,,,,,,,,,,\n"
        "5,,,,,,,,False,False,,,,,,,,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/dataset")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()

    create_structure_objects(structure)

    comments = Comment.objects.filter(content_type=ContentType.objects.get_for_model(Property))
    assert comments.count() == 2
    assert comments.first().body == 'Reikšmė "False" turi būti boolean tipo. Viena iš: true, false'
    assert comments.last().body == 'Reikšmė "True" turi būti boolean tipo. Viena iš: true, false'

    assert Enum.objects.count() == 1
    assert Enum.objects.first().enumitem_set.count() == 0  # No enum-items created due to errors.


def test_structure_number_enums(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
        ",datasets/gov/ivpk/example,,,,,,,,,,,,,,,,\n"
        ",,,,Dataset,,,,,,1,,,,,,,\n"
        ",,,,,type,number required,,TypeID/text(),,,,,4,,,,,,,\n"
        ",,,,,,enum,,1.1,1.2,,,,,,,,,,,\n"
        ",,,,,,,,1.3,1.4,,,,,,,,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/example")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()

    create_structure_objects(structure)

    assert Comment.objects.filter(content_type=ContentType.objects.get_for_model(Property)).count() == 0
    assert Enum.objects.count() == 1
    enum = Enum.objects.first()
    enum_items = enum.enumitem_set.all()
    assert enum_items.count() == 2
    assert _item_values(enum_items, "prepare") == ["1.2", "1.4"]


@pytest.mark.django_db
def test_unresolvable_ref_creates_structure_error_comment(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "1,,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,continent,ref,nonexistent/Continent,,,5,,,open,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    model = Model.objects.get(element_uuid="1")
    model_ct = ContentType.objects.get_for_model(Model)
    error_comments = Comment.objects.filter(
        type=Comment.STRUCTURE_ERROR,
        content_type=model_ct,
        object_id=model.pk,
    )
    assert error_comments.count() == 1
    assert error_comments.first().body == (
        "Nepavyko susieti savybės „continent“ per nurodytą ryšį „datasets/gov/ivpk/adp/nonexistent/Continent“. "
        "Įsitikinkite, kad nurodytas modelis egzistuoja."
    )


@pytest.mark.django_db
def test_resolvable_ref_does_not_create_structure_error_comment(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "1,,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,continent,ref,Continent,,,5,,,open,,,,,,\n"
        "2,,,,Continent,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,,,,,,\n"
    )
    structure = DatasetStructureFactory(file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)))
    structure.dataset.current_structure = structure
    structure.dataset.save()
    create_structure_objects(structure)

    content_type_model = ContentType.objects.get_for_model(Model)
    assert Comment.objects.filter(type=Comment.STRUCTURE_ERROR, content_type=content_type_model).count() == 0


def test_generate_mermaid(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "4,,,,Licence,,,,,,,,,,,,,,\n"
        "5,,,,,id,integer,,,,,,,,,,,,\n"
        "6,,,,,catalog,ref,Catalog,,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "7,,,,Catalog,,,,,,,,,,,,,,\n"
        "8,,,,,id,integer,,,,,,,,,,,,\n"
    )

    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description", metadata="datasets/gov/ivpk/adp"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)
    mermaid = generate_mermaid_diagram(structure.dataset, version)
    assert (
        """
classDiagram
class `datasets_x2f_gov_x2f_ivpk_x2f_adp_x2f_Licence`["Licence"]:::Entity {
«optional»
id : integer [0..1]
}
class `datasets_x2f_gov_x2f_ivpk_x2f_adp_x2f_Catalog`["Catalog"]:::Entity {
«optional»
id : integer [0..1]
}

`datasets_x2f_gov_x2f_ivpk_x2f_adp_x2f_Licence` --> "[0..1]" `datasets_x2f_gov_x2f_ivpk_x2f_adp_x2f_Catalog` : catalog<br/>«optional»
classDef Concept stroke:#8FB58F,fill:#F0FDF0,color:#000000;
classDef Entity stroke:#9D8787,fill:#F5E8DF,color:#000000;
"""
        in mermaid
    )

    base_url = f"{settings.META_SITE_PROTOCOL}://{settings.META_SITE_DOMAIN}"
    dataset_pk = structure.dataset.pk
    version_pk = version.pk
    assert (
        f"click `datasets_x2f_gov_x2f_ivpk_x2f_adp_x2f_Licence` href "
        f'"{base_url}/datasets/{dataset_pk}/versions/{version_pk}/models/Licence/"'
    ) in mermaid
    assert (
        f"click `datasets_x2f_gov_x2f_ivpk_x2f_adp_x2f_Catalog` href "
        f'"{base_url}/datasets/{dataset_pk}/versions/{version_pk}/models/Catalog/"'
    ) in mermaid


@pytest.mark.django_db
def test_generate_mermaid_model_click_links(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "4,,,,Licence,,,,,,,,,,,,,,\n"
        "5,,,,,id,integer,,,,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
        "7,,,,Catalog,,,,,,,,,,,,,,\n"
        "8,,,,,id,integer,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)

    result = _generate_mermaid_model_click_links(structure.dataset, version)

    base_url = f"{settings.META_SITE_PROTOCOL}://{settings.META_SITE_DOMAIN}"
    dataset_pk = structure.dataset.pk
    version_pk = version.pk
    assert (
        f"click `datasets_x2f_gov_x2f_ivpk_x2f_adp_x2f_Licence` href "
        f'"{base_url}/datasets/{dataset_pk}/versions/{version_pk}/models/Licence/"'
    ) in result
    assert (
        f"click `datasets_x2f_gov_x2f_ivpk_x2f_adp_x2f_Catalog` href "
        f'"{base_url}/datasets/{dataset_pk}/versions/{version_pk}/models/Catalog/"'
    ) in result


@pytest.mark.django_db
@pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
def test_generate_mermaid_with_base_chain_across_datasets(app: DjangoTestApp):
    grandparent_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "40,datasets/gov/grand/dataset,,,,,,,,,,,,,,,,,\n"
        "41,,,,GrandparentModel,,,id,,,,,,,,,,,\n"
        "42,,,,,id,integer,,,,,,,,,,,,\n"
    )
    grandparent_structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=grandparent_manifest)),
        dataset=DatasetFactory(
            organization=OrganizationFactory(whitelisted_names=["datasets/gov/grand/"]),
            metadata="datasets/gov/grand/dataset",
        ),
    )
    grandparent_structure.dataset.current_structure = grandparent_structure
    grandparent_structure.dataset.save()
    grandparent_version = import_structure(grandparent_structure)
    grandparent_version.status = VersionStatus.STABLE
    grandparent_version.save()

    parent_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "30,datasets/gov/parent/dataset,,,,,,,,,,,,,,,,,\n"
        "31,,,datasets/gov/grand/dataset/GrandparentModel,,,,,,,,,,,,,,,\n"
        "32,,,,ParentModel,,,id,,,,,,,,,,,\n"
        "33,,,,,id,integer,,,,,,,,,,,,\n"
        ",,,/,,,,,,,,,,,,,,,\n"
    )
    parent_structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=parent_manifest)),
        dataset=DatasetFactory(
            organization=OrganizationFactory(whitelisted_names=["datasets/gov/parent/"]),
            metadata="datasets/gov/parent/dataset",
        ),
    )
    parent_structure.dataset.current_structure = parent_structure
    parent_structure.dataset.save()
    parent_version = import_structure(parent_structure)
    parent_version.status = VersionStatus.STABLE
    parent_version.save()

    main_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,\n"
        "2,,,datasets/gov/parent/dataset/ParentModel,,,,,,,,,,,,,,,\n"
        "3,,,,ChildModel,,,id,,,,,,,,,,,\n"
        "4,,,,,id,integer,,,,,,,,,,,,\n"
        ",,,/,,,,,,,,,,,,,,,\n"
    )
    main_structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=main_manifest)),
        dataset=DatasetFactory(
            title="Main",
            description="Root",
            organization=OrganizationFactory(whitelisted_names=["datasets/gov/main/"]),
            metadata="datasets/gov/main/dataset",
        ),
    )
    main_structure.dataset.current_structure = main_structure
    main_structure.dataset.save()
    main_version = import_structure(main_structure)

    mermaid = generate_mermaid_diagram(main_structure.dataset, main_version)

    assert (
        """
classDiagram
namespace `datasets/gov/grand/dataset` {
class `datasets_x2f_gov_x2f_grand_x2f_dataset_x2f_GrandparentModel`["GrandparentModel"]:::Entity {
«optional»
id : integer [0..1]
}
}
namespace `datasets/gov/parent/dataset` {
class `datasets_x2f_gov_x2f_parent_x2f_dataset_x2f_ParentModel`["ParentModel"]:::Entity {
«optional»
id : integer [0..1]
}
}
class `datasets_x2f_gov_x2f_main_x2f_dataset_x2f_ChildModel`["ChildModel"]:::Entity {
«optional»
id : integer [0..1]
}

`datasets_x2f_gov_x2f_main_x2f_dataset_x2f_ChildModel` --|> `datasets_x2f_gov_x2f_parent_x2f_dataset_x2f_ParentModel`
`datasets_x2f_gov_x2f_parent_x2f_dataset_x2f_ParentModel` --|> `datasets_x2f_gov_x2f_grand_x2f_dataset_x2f_GrandparentModel`
"""
        in mermaid
    )

    base_url = f"{settings.META_SITE_PROTOCOL}://{settings.META_SITE_DOMAIN}"
    child_url = reverse(
        "model-structure",
        kwargs={"pk": main_structure.dataset.pk, "version_id": main_version.pk, "model": "ChildModel"},
    )
    parent_url = reverse(
        "model-structure",
        kwargs={"pk": parent_structure.dataset.pk, "version_id": parent_version.pk, "model": "ParentModel"},
    )
    grandparent_url = reverse(
        "model-structure",
        kwargs={
            "pk": grandparent_structure.dataset.pk,
            "version_id": grandparent_version.pk,
            "model": "GrandparentModel",
        },
    )
    assert f'click `datasets_x2f_gov_x2f_main_x2f_dataset_x2f_ChildModel` href "{base_url}{child_url}"' in mermaid
    assert f'click `datasets_x2f_gov_x2f_parent_x2f_dataset_x2f_ParentModel` href "{base_url}{parent_url}"' in mermaid
    assert (
        f'click `datasets_x2f_gov_x2f_grand_x2f_dataset_x2f_GrandparentModel` href "{base_url}{grandparent_url}"'
        in mermaid
    )


@pytest.mark.django_db
@pytest.mark.parametrize("use_version", [False, True])
def test_structure_export__scopes(app: DjangoTestApp, use_version):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "2,,,,Country,,,,,,,,,,,,,,\n"
        "3,,,,,,scope,ids,,select(id),,,,,,,,,\n"
        "4,,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifikatorius,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()

    expected_output = (
        "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,,Title,Description\r\n"
        ",,,,,,,,,,,,,,,,,,,,\r\n"
        "2,,,,Country,,,,,,,,,,develop,,,,,,\r\n"
        "3,,,,,,scope,ids,,,select(id),,,,,,,,,,\r\n"
        "4,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
    )

    if use_version:
        metadata_version = VersionFactory(dataset=structure.dataset)
        import_structure(structure, metadata_version)
        resp = app.get(reverse("dataset-structure-export", args=[structure.dataset.pk, metadata_version.pk]))
    else:
        import_structure(structure)
        resp = app.get(reverse("dataset-structure-export-no-version", args=[structure.dataset.pk]))

    assert resp.text == expected_output


def test_mermaid_safe():
    assert _mermaid_safe('a#}b`"<img>c') == "a#35;#125;b#96;#34;#60;img#62;c"
    assert _mermaid_safe("line1\r\nline2") == "line1  line2"
    assert _mermaid_safe("datasets/gov/ivpk/adp/Clean") == "datasets/gov/ivpk/adp/Clean"
    assert _mermaid_safe("") == ""
    assert _mermaid_safe(None) is None


@pytest.mark.django_db
def test_generate_mermaid_click_link_escapes_malicious_name(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "4,,,,/datasets/gov/ivpk/ev}il/Bad,,,,,,,,,,,,,,\n"
        "5,,,,,id,integer,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)

    result = _generate_mermaid_model_click_links(structure.dataset, version)

    base_url = f"{settings.META_SITE_PROTOCOL}://{settings.META_SITE_DOMAIN}"
    dataset_pk = structure.dataset.pk
    version_pk = version.pk

    assert (
        f"click `datasets_x2f_gov_x2f_ivpk_x2f_ev_x7d_il_x2f_Bad` href "
        f'"{base_url}/datasets/{dataset_pk}/versions/{version_pk}/models/Bad/"'
    ) in result
    assert "ev}il" not in result


def test_generate_mermaid_click_links_skips_model_without_name(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "4,,,,Licence,,,,,,,,,,,,,,\n"
        "5,,,,,id,integer,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)
    unnamed = ModelElement(uuid="unnamed", name="")
    with patch("vitrina.structure.services.model_elements", return_value=[unnamed, *model_elements(version)]):
        result = _generate_mermaid_model_click_links(structure.dataset, version)

    base_url = f"{settings.META_SITE_PROTOCOL}://{settings.META_SITE_DOMAIN}"
    dataset_pk = structure.dataset.pk
    version_pk = version.pk
    assert (
        f"click `datasets_x2f_gov_x2f_ivpk_x2f_adp_x2f_Licence` href "
        f'"{base_url}/datasets/{dataset_pk}/versions/{version_pk}/models/Licence/"'
    ) in result
    assert '/models/"' not in result


def _structure_row_counts() -> dict[str, int]:
    return {
        "version": Version.objects.count(),
        "metadata": Metadata.objects.count(),
        "model": Model.objects.count(),
        "property": Property.objects.count(),
        "comment": Comment.objects.count(),
        "task": Task.objects.count(),
    }


@pytest.mark.django_db
@pytest.mark.parametrize("status", [VersionStatus.PRE_RELEASE, VersionStatus.STABLE])
def test_create_structure_objects_rejects_frozen_version(status):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Animal,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = VersionFactory(dataset=structure.dataset, status=status)
    before = _structure_row_counts()

    with pytest.raises(FrozenVersionError):
        create_structure_objects(structure, version)

    assert _structure_row_counts() == before


@pytest.mark.django_db
def test_create_structure_objects_accepts_draft_version():
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Animal,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = VersionFactory(dataset=structure.dataset, status=VersionStatus.DRAFT)

    create_structure_objects(structure, version)

    assert Model.objects.filter(metadata_version=version).count() == 1
    assert Property.objects.filter(metadata_version=version).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("status", [VersionStatus.PRE_RELEASE, VersionStatus.STABLE])
def test_write_legacy_element_rejects_frozen_version(status):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, status=status)
    before = _structure_row_counts()

    with pytest.raises(FrozenVersionError):
        _write_legacy_element(
            struct.Metadata(),
            Model(dataset=dataset, metadata_version=version),
            version,
        )

    assert _structure_row_counts() == before


def _header_uuid(version: Version) -> str:
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    ).uuid


def _element_uuids(version: Version) -> set[tuple[str, str]]:
    rows = VersionElement.objects.filter(version=version, current_id__isnull=False)
    return {(row.uuid, row.element_type.model) for row in rows}


@pytest.mark.django_db
def test_a_re_import_keeps_the_header_uuid_when_the_metadata_rows_are_gone():
    # The header has no id cell, so its uuid comes from the element row of its name (spec 6.2, 35-1-05 D-017).
    # The older version keeps `Dataset.name` working, because the name is the first `Metadata` row of the dataset.
    dataset = _dataset(_name("header-identity"))
    csv = _csv(
        _name("header-identity"),
        prefixes=0,
        rows=[
            {"model": "Person", "ref": "id", "id": "5c1e0a8e-3333-4a6b-8f7a-000000000011"},
            {"property": "id", "type": "integer", "count": "5", "id": "5c1e0a8e-3333-4a6b-8f7a-000000000012"},
        ],
    )
    released = _import(dataset, csv)
    Version.objects.filter(pk=released.pk).update(draft=False, major=1, minor=0, patch=0)
    header_uuid = _header_uuid(released)

    draft = _import(dataset, csv)
    assert _header_uuid(draft) == header_uuid

    Metadata.objects.filter(metadata_version=draft).delete()
    before = _element_uuids(draft)
    _import(dataset, csv, draft)

    assert _header_uuid(draft) == header_uuid
    assert _element_uuids(draft) == before


# The ids of the model, the property and the resource of the loader test. The other rows have no id cell, so their uuids
# come from the import's lookup of the existing rows (spec 6.2, 35-1-06).
LOADER_MODEL_ID = "5c1e0a8e-4444-4a6b-8f7a-000000000001"
LOADER_PROPERTY_ID = "5c1e0a8e-4444-4a6b-8f7a-000000000002"
LOADER_RESOURCE_ID = "5c1e0a8e-4444-4a6b-8f7a-000000000003"
LOADER_STATUS_ID = "5c1e0a8e-4444-4a6b-8f7a-000000000004"


def _loader_rows() -> list[dict]:
    return [
        {"type": "prefix", "ref": "pd", "uri": "http://example.com/pd/"},
        {"type": "enum", "ref": "Status", "prepare": '"ACTIVE"', "title": "Aktyvus"},
        {"prepare": '"INACTIVE"', "title": "Neaktyvus"},
        {"model": "Person", "ref": "id", "id": LOADER_MODEL_ID, "title": "Asmuo"},
        {"type": "comment", "ref": "note", "title": "Komentaras"},
        {"type": "scope", "ref": "ids", "prepare": "select(id)", "title": "Identifikatoriai"},
        {"property": "id", "type": "integer", "count": "5", "id": LOADER_PROPERTY_ID},
        {"property": "status", "type": "string", "id": LOADER_STATUS_ID},
        {"type": "enum", "prepare": "'ACTIVE'", "title": "Aktyvus"},
        {
            "resource": "case",
            "type": "xml",
            "source": "https://example.com/case",
            "prepare": "http(body: xml)",
            "id": LOADER_RESOURCE_ID,
        },
        {"type": "param", "ref": "result", "prepare": '"ONE"', "title": "Vienas"},
        {"prepare": '"TWO"', "title": "Du"},
    ]


def _element_rows(version: Version) -> set[tuple]:
    rows = VersionElement.objects.filter(version=version, current_id__isnull=False)
    return {(row.uuid, row.element_type_id, row.index, row.current_id) for row in rows}


@pytest.mark.django_db
def test_a_re_import_keeps_the_uuids_of_prefixes_enums_params_scopes_and_comments_without_metadata_rows():
    # A released version keeps `Dataset.name`, the first `Metadata` row of the dataset, when the draft's rows are gone.
    dataset = _dataset(_name("loader-identity"))
    csv = _csv(_name("loader-identity"), rows=_loader_rows())
    released = _import(dataset, csv)
    Version.objects.filter(pk=released.pk).update(draft=False, major=1, minor=0, patch=0)
    version = _import(dataset, csv)
    before = _element_rows(version)
    kinds = {row.element_type.model for row in VersionElement.objects.filter(version=version, current_id__isnull=False)}
    assert kinds >= {
        "prefixelement",
        "enumelement",
        "enumitemelement",
        "modelscopeelement",
        "structurecomment",
        "paramelement",
        "paramitemelement",
    }

    Metadata.objects.filter(metadata_version=version).delete()
    _import(dataset, csv, version)

    assert not Comment.objects.filter(object_id=version.pk, type=Comment.STRUCTURE_ERROR).exists()
    assert _element_rows(version) == before


def _legacy_loader_counts(version: Version) -> dict[str, int]:
    return {
        "enum": Enum.objects.filter(metadata_version=version).count(),
        "enum_item": EnumItem.objects.filter(metadata_version=version).count(),
        "param": Param.objects.filter(metadata_version=version).count(),
        "param_item": ParamItem.objects.filter(metadata_version=version).count(),
    }


@pytest.mark.django_db
def test_a_re_import_keeps_the_element_rows_when_the_legacy_enum_and_param_rows_are_gone():
    # The element rows are the identity; the legacy list, param and item rows are write handles that come back (D-020).
    dataset = _dataset(_name("loader-legacy"))
    csv = _csv(_name("loader-legacy"), rows=_loader_rows())
    released = _import(dataset, csv)
    Version.objects.filter(pk=released.pk).update(draft=False, major=1, minor=0, patch=0)
    version = _import(dataset, csv)
    before = _element_rows(version)
    legacy_before = _legacy_loader_counts(version)
    assert all(legacy_before.values())

    Metadata.objects.filter(metadata_version=version).delete()
    for model in (Enum, EnumItem, Param, ParamItem):
        model.objects.filter(metadata_version=version).delete()
    _import(dataset, csv, version)

    assert not Comment.objects.filter(object_id=version.pk, type=Comment.STRUCTURE_ERROR).exists()
    assert _element_rows(version) == before
    assert _legacy_loader_counts(version) == legacy_before


def _model_and_property_rows(version: Version) -> set[tuple]:
    rows = VersionElement.objects.filter(version=version, current_id__isnull=False)
    model_type = ContentType.objects.get_for_model(ModelElement)
    property_type = ContentType.objects.get_for_model(PropertyElement)
    result = set()
    for row in rows:
        if row.element_type_id == model_type.pk:
            result.add(("model", row.uuid, row.current.name, row.index))
        elif row.element_type_id == property_type.pk:
            result.add(("property", row.uuid, row.current.name, row.current.model_uuid, row.index))
    return result


@pytest.mark.django_db
def test_a_re_import_keeps_the_model_and_property_uuids_parents_and_order_when_the_metadata_rows_are_gone():
    # The models and properties have no id cell, so their uuids come from the element rows of their names and of their
    # model (spec 6.2, 35-1-07). The released version keeps `Dataset.name` working, as in the test above.
    dataset = _dataset(_name("model-identity"))
    csv = _csv(
        _name("model-identity"),
        rows=[
            {"model": "Person", "ref": "id", "title": "Asmuo"},
            {"property": "id", "type": "integer", "count": "5"},
            {"property": "name", "type": "string"},
            {"model": "Place", "ref": "code", "title": "Vieta"},
            {"property": "code", "type": "string", "count": "3"},
            {"property": "label", "type": "string"},
        ],
    )
    released = _import(dataset, csv)
    Version.objects.filter(pk=released.pk).update(draft=False, major=1, minor=0, patch=0)
    version = _import(dataset, csv)
    before = _model_and_property_rows(version)
    assert {row[2].rsplit("/", 1)[-1] for row in before if row[0] == "model"} == {"Person", "Place"}
    assert len([row for row in before if row[0] == "property"]) == 4

    Metadata.objects.filter(metadata_version=version).delete()
    _import(dataset, csv, version)

    assert _model_and_property_rows(version) == before


@pytest.mark.django_db
def test_mermaid_click_link_of_a_model_element_without_a_legacy_row(app: DjangoTestApp):
    """A model of the version with only its element row gets its click link (task 35-1-13 unit 08, D-060)."""
    from tests.structure.helpers import add_model_element
    from vitrina.structure.services import _mermaid_id

    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model_element(version, "datasets/gov/ivpk/adp/Licence")

    result = _generate_mermaid_model_click_links(version.dataset, version)

    base_url = f"{settings.META_SITE_PROTOCOL}://{settings.META_SITE_DOMAIN}"
    assert (
        f"click `{_mermaid_id('datasets/gov/ivpk/adp/Licence')}` href "
        f'"{base_url}/datasets/{version.dataset.pk}/versions/{version.pk}/models/Licence/"'
    ) in result


@pytest.mark.django_db
def test_mermaid_click_link_of_a_dependent_model_without_a_legacy_row():
    """A dependent model with only its element row in the pinned version gets its click link (task 36-02, D-060)."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from tests.structure.test_dependency_walk import CONSUMER_CSV, REGION, _release
    from tests.structure.test_manifest_dependencies import A_CSV, GROUP, _dependency
    from vitrina.structure.services import _mermaid_id, add_relation, create_draft

    provider = _dataset(f"{GROUP}a")
    v1 = _release(_import(provider, A_CSV), 1)
    _release(create_draft(provider, parent=v1), 2)
    consumer_version = _import(_dataset(f"{GROUP}consumer"), CONSUMER_CSV)
    add_relation(consumer_version, _dependency(), provider, target_version=v1)
    Model.objects.filter(dataset=provider).delete()

    with CaptureQueriesContext(connection) as queries:
        result = _generate_mermaid_model_click_links(consumer_version.dataset, consumer_version)

    base_url = f"{settings.META_SITE_PROTOCOL}://{settings.META_SITE_DOMAIN}"
    assert (
        f'click `{_mermaid_id(REGION)}` href "{base_url}/datasets/{provider.pk}/versions/{v1.pk}/models/Region/"'
    ) in result
    sql = "\n".join(query["sql"] for query in queries.captured_queries)
    assert not re.search(r'(FROM|JOIN) "model"', sql)
