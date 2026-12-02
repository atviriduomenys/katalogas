import csv
import io
import json
import re
import uuid
from http import HTTPStatus
from urllib.parse import unquote

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from bs4 import BeautifulSoup
from django_webtest import DjangoTestApp
from unittest.mock import Mock, patch

from factory.django import FileField
from pygments import highlight
from pygments.formatters.html import HtmlFormatter
from pygments.lexers.data import JsonLexer
from pygments.lexers.special import TextLexer
from pygments.styles import get_style_by_name
from reversion import create_revision
from reversion.models import Version

from tests.structure.helpers import metadata_of
from tests.structure.helpers import add_distribution_element, import_structure
from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_forms import PLAIN_ITEM, UPDATE_ITEM, _enum_import, _routed, _uuid_of
from tests.structure.test_element_rows import add_element, add_model, add_property, mirror_legacy_structure
from tests.structure.test_manifest_dependencies import _dataset, _import
from tests.structure.test_param_element import _resource_with_param
from vitrina.structure.element_reads import param_lines
from vitrina.structure.services import param_uuid
from vitrina.structure.views import _legacy_object
from vitrina.cms.factories import FilerFileFactory
from vitrina.comments.models import Comment
from vitrina.datasets.factories import DatasetStructureFactory, DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.orgs.factories import RepresentativeFactory, OrganizationFactory
from vitrina.orgs.models import Representative, Organization
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.models import DatasetDistribution
from vitrina.settings import SPINTA_SERVER_URL
from vitrina.structure import VersionStatus, UMLDiagramStatus
from vitrina.classifiers.factories import StatusFactory
from vitrina.structure.factories import (
    EnumFactory,
    EnumItemFactory,
    ModelFactory,
    ModelScopeFactory,
    MetadataFactory,
    PropertyFactory,
    VersionFactory,
    UMLDiagramFactory,
    get_or_create_root_draft,
)
from vitrina.structure.models import (
    BaseElement,
    EnumElement,
    EnumItemElement,
    ModelElement,
    ModelScopeElement,
    PrefixElement,
    PropertyElement,
    Metadata,
    ModelScope,
    Enum,
    EnumItem,
    Model,
    Property,
    PropertyList,
    UMLDiagram,
    Manifest,
    DistributionElement,
    VersionElement,
)
from vitrina.datasets.structure import read
from vitrina.structure.manifest_build import build_manifest
from vitrina.structure.services import create_structure_objects, enum_uuid, generate_mermaid_diagram
from vitrina.structure.views import ModelCreateView
from vitrina.users.factories import UserFactory
from vitrina.utils import RevisionComment, RevisionSource


class BaseTestCreateManifest:
    def _create_manifest(
        self, manifest: str, title: str = "", description: str = "", whitelisted_names: list[str] | None = None
    ) -> Dataset:
        state = read(csv.DictReader(io.StringIO(manifest)))
        dataset_name = next(iter(state.manifest.datasets), "datasets/gov/ivpk/dataset")
        dataset = DatasetFactory(
            title=title,
            description=description,
            metadata=dataset_name,
            organization=OrganizationFactory(whitelisted_names=whitelisted_names if whitelisted_names else []),
        )
        structure = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
        )
        structure.dataset.current_structure = structure
        structure.dataset.save()
        import_structure(structure)
        dataset.refresh_from_db()
        return dataset


@pytest.mark.django_db
def test_model_data(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop_1", "string"), ("prop_2", "integer")])
    dataset = version.dataset
    data = {
        "_data": [
            {"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "prop_1": "test 1", "prop_2": 1},
            {"_id": "5bfd5a54-0ded-4803-9363-349f6e1b4523", "prop_1": "test 2", "prop_2": 2},
        ]
    }
    resp = app.post(reverse("model-data-table", args=[dataset.pk, version.pk, "TestModel"]), {"data": json.dumps(data)})
    assert resp.context["headers"] == ["_id", "prop_1", "prop_2"]
    assert list(resp.context["properties"]) == ["prop_1", "prop_2"]
    assert resp.context["tags"] == []
    assert resp.context["select"] == "select(*)"
    assert resp.context["selected_cols"] == ["_id", "prop_1", "prop_2"]


@pytest.mark.django_db
def test_model_data_select(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop_1", "string"), ("prop_2", "integer")])
    dataset = version.dataset

    data = {"_data": [{"prop_1": "test 1"}, {"prop_1": "test 2"}]}
    resp = app.post(
        reverse("model-data-table", args=[dataset.pk, version.pk, "TestModel"]),
        {
            "data": json.dumps(data),
            "query": "?select(prop_1)",
        },
    )
    assert resp.context["headers"] == ["prop_1"]
    assert resp.context["tags"] == []
    assert resp.context["select"] == "select(prop_1)"
    assert resp.context["selected_cols"] == ["prop_1"]


@pytest.mark.django_db
def test_model_data_sort(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop_1", "string"), ("prop_2", "integer")])
    dataset = version.dataset

    data = {
        "_data": [
            {"prop_1": "test 2"},
            {"prop_1": "test 1"},
        ]
    }
    resp = app.post(
        reverse("model-data-table", args=[dataset.pk, version.pk, "TestModel"]),
        {
            "data": json.dumps(data),
            "query": "?select(prop_1)&sort(-prop_1)",
        },
    )
    assert resp.context["headers"] == ["prop_1"]
    assert resp.context["tags"] == ["sort(-prop_1)"]
    assert resp.context["select"] == "select(prop_1)"
    assert resp.context["selected_cols"] == ["prop_1"]


@pytest.mark.django_db
@pytest.mark.parametrize("operator", ["=", "<><=", ">="])
def test_model_data_with_compare_operators(app: DjangoTestApp, operator: str):
    version = VersionFactory()
    _data_model(version, [("prop_1", "string"), ("prop_2", "integer")])
    dataset = version.dataset

    data = {
        "_data": [
            {"prop_2": 2},
        ]
    }
    resp = app.post(
        reverse("model-data-table", args=[dataset.pk, version.pk, "TestModel"]),
        {
            "data": json.dumps(data),
            "query": f"?select(prop_2)&prop_2{operator}2",
        },
    )
    assert resp.context["headers"] == ["prop_2"]
    assert resp.context["tags"] == [f"prop_2{operator}2"]
    assert resp.context["select"] == "select(prop_2)"
    assert resp.context["selected_cols"] == ["prop_2"]


@pytest.mark.django_db
@pytest.mark.parametrize("operator", ["contains", "startswith", "endswith"])
def test_model_data_with_string_operators(app: DjangoTestApp, operator: str):
    version = VersionFactory()
    _data_model(version, [("prop_1", "string"), ("prop_2", "integer")])
    dataset = version.dataset

    data = {
        "_data": [
            {"prop_1": "test 1"},
        ]
    }
    resp = app.post(
        reverse("model-data-table", args=[dataset.pk, version.pk, "TestModel"]),
        {
            "data": json.dumps(data),
            "query": f"?select(prop_1)&{operator}('test')",
        },
    )
    assert resp.context["headers"] == ["prop_1"]
    assert resp.context["tags"] == [f"{operator}('test')"]
    assert resp.context["select"] == "select(prop_1)"
    assert resp.context["selected_cols"] == ["prop_1"]


@pytest.mark.django_db
def test_model_data_page_contains_correct_table_url(client):
    user = UserFactory(is_staff=True)
    client.force_login(user)

    version = VersionFactory()
    dataset = version.dataset
    _data_model(version, [("prop", "string")])

    resp = client.get(reverse("model-data", kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "TestModel"}))

    assert resp.status_code == 200

    expected_url = reverse(
        "model-data-table",
        kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "TestModel"},
    )

    assert expected_url in resp.content.decode()


@pytest.mark.django_db
def test_object_data_page_posts_the_table_to_the_versioned_route(client):
    user = UserFactory(is_staff=True)
    client.force_login(user)

    version = VersionFactory()
    dataset = version.dataset
    _data_model(version, [("prop", "string")])
    object_id = "c7d66fa2-a880-443d-8ab5-2ab7f9c79886"

    resp = client.get(
        reverse(
            "object-data", kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "TestModel", "uuid": object_id}
        )
    )

    assert resp.status_code == 200

    expected_url = reverse(
        "object-data-table",
        kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "TestModel", "uuid": object_id},
    )

    assert expected_url in resp.content.decode()


@pytest.mark.django_db
def test_object_data(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop_1", "string"), ("prop_2", "integer")])
    dataset = version.dataset

    data = {"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "prop_1": "test 1", "prop_2": 1}
    resp = app.post(
        reverse(
            "object-data-table", args=[dataset.pk, version.pk, "TestModel", "c7d66fa2-a880-443d-8ab5-2ab7f9c79886"]
        ),
        {
            "data": json.dumps(data),
        },
    )
    assert resp.context["headers"] == ["_id", "prop_1", "prop_2"]
    assert list(resp.context["properties"]) == ["prop_1", "prop_2"]


@pytest.mark.django_db
def test_structure_tab_from_dataset_detail(app: DjangoTestApp):
    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="string",
        metadata_version=version,
    )

    resp = app.get(dataset.get_absolute_url()).follow()
    resp = resp.click(linkid="structure_tab").follow()
    assert resp.request.path == reverse("dataset-structure", args=[dataset.pk, version.pk])


def _element_model(version) -> None:
    """The model `TestModel` of the test dataset, with one string property `prop`, as element rows (spec 6.2)."""
    add_model(version, "m-1", "test/dataset/TestModel")
    add_property(version, "p-1", "m-1", "prop", type="string", access="public")


def _structure_model_page(version, name: str = "TestModel") -> str:
    return reverse("model-structure", kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": name})


def _structure_property_page(version, name: str = "TestModel", prop: str = "prop") -> str:
    return reverse(
        "property-structure", kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": name, "prop": prop}
    )


@pytest.mark.django_db
def test_structure_tab_from_model_structure(app: DjangoTestApp):
    version = VersionFactory()
    _element_model(version)

    resp = app.get(_structure_model_page(version))
    resp = resp.click(linkid="structure_tab")
    assert resp.request.path == reverse("dataset-structure", args=[version.dataset.pk, version.pk])


@pytest.mark.django_db
def test_structure_tab_from_property_structure(app: DjangoTestApp):
    version = VersionFactory()
    _element_model(version)

    resp = app.get(_structure_property_page(version))
    resp = resp.click(linkid="structure_tab")
    assert resp.request.path == reverse("dataset-structure", args=[version.dataset.pk, version.pk])


@pytest.mark.django_db
def test_structure_tab_from_model_data(app: DjangoTestApp):
    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    _element_model(version)
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="string",
        metadata_version=version,
    )

    resp = app.get(model.get_data_url())
    resp = resp.click(linkid="structure_tab")
    assert resp.request.path == model.get_absolute_url()


@pytest.mark.skip(reason="Not sure if test is correct")
@pytest.mark.django_db
def test_data_tab_from_dataset_detail(app: DjangoTestApp):
    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="string",
        metadata_version=version,
    )

    resp = app.get(dataset.get_absolute_url())

    resp = resp.click(linkid="data_tab")
    assert resp.request.path == model.get_data_url()


@pytest.mark.django_db
def test_data_tab_from_dataset_structure(app: DjangoTestApp):
    version = VersionFactory()
    dataset = version.dataset
    add_model(version, "m-1", "test/dataset/TestModel")
    add_property(version, "p-1", "m-1", "prop", access="public")

    resp = app.get(reverse("dataset-structure", args=[dataset.pk, version.pk]))
    assert resp.html.find(id="data_tab")["href"] == reverse(
        "model-data", kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "TestModel"}
    )


@pytest.mark.parametrize("structure_view", ["dataset-structure", "dataset-structure-history"])
@pytest.mark.django_db
def test_history_tab_from_dataset_structure(app: DjangoTestApp, structure_view: str):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="string",
        metadata_version=version,
    )

    resp = app.get(reverse(structure_view, args=[dataset.pk, version.pk]))
    view = resp.context["view"]

    history_url = view.get_history_url()
    resp = resp.click(linkid="history-tab")
    assert resp.request.path == history_url


@pytest.mark.django_db
def test_history_tab_from_model_history(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    version = VersionFactory()
    _element_model(version)

    resp = app.get(reverse("model-history", args=[version.dataset.pk, version.pk, "TestModel"]))
    view = resp.context["view"]

    history_url = view.get_history_url()
    resp = resp.click(linkid="history-tab")
    assert resp.request.path == history_url


@pytest.mark.django_db
def test_history_tab_from_property_history(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    version = VersionFactory()
    _element_model(version)

    resp = app.get(reverse("property-history", args=[version.dataset.pk, version.pk, "TestModel", "prop"]))
    view = resp.context["view"]

    history_url = view.get_history_url()
    resp = resp.click(linkid="history-tab")
    assert resp.request.path == history_url


@pytest.mark.django_db
def test_data_tab_from_model_structure(app: DjangoTestApp):
    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    _element_model(version)
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="string",
        metadata_version=version,
    )

    resp = app.get(model.get_absolute_url())
    resp = resp.click(linkid="data_tab")
    assert resp.request.path == model.get_data_url()


@pytest.mark.django_db
def test_data_tab_from_property_structure(app: DjangoTestApp):
    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    _element_model(version)
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="string",
        metadata_version=version,
    )

    resp = app.get(prop.get_absolute_url())
    resp = resp.click(linkid="data_tab")
    assert resp.request.path == model.get_data_url()


@pytest.mark.django_db
def test_data_tab_from_object_data(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    resp = app.get(reverse("object-data", args=[dataset.pk, version.pk, "TestModel", str(uuid.uuid4())]))
    resp = resp.click(linkid="data_tab")
    assert resp.request.path == reverse("model-data", args=[dataset.pk, version.pk, "TestModel"])


@pytest.mark.django_db
def test_private_model(app: DjangoTestApp):
    user = UserFactory()
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,,dct:title,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,private,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)

    resp = app.get(reverse("dataset-structure", args=[structure.dataset.pk, version.pk]))
    assert [row.full_name for row in resp.context["models"]] == ["datasets/gov/ivpk/adp/Country"]

    resp = app.get(reverse("model-structure", args=[structure.dataset.pk, version.pk, "City"]), expect_errors=True)
    assert resp.status_code == 403


@pytest.mark.django_db
def test_private_model_with_access(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
        ",,,,City,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,private,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)

    ct = ContentType.objects.get_for_model(structure.dataset)
    representative = RepresentativeFactory(
        content_type=ct, object_id=structure.dataset.pk, role=Representative.RESOURCE_MANAGER
    )
    app.set_user(representative.user)

    resp = app.get(reverse("dataset-structure", args=[structure.dataset.pk, version.pk]))
    assert [row.full_name for row in resp.context["models"]] == [
        "datasets/gov/ivpk/adp/City",
        "datasets/gov/ivpk/adp/Country",
    ]

    resp = app.get(reverse("model-structure", args=[structure.dataset.pk, version.pk, "City"]))
    assert resp.status_code == 200


@pytest.mark.django_db
def test_private_property(app: DjangoTestApp):
    user = UserFactory()
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)

    resp = app.get(reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]))
    assert [prop.name for prop in resp.context["props"]] == ["id"]

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "title"]), expect_errors=True
    )
    assert resp.status_code == 403


@pytest.mark.django_db
def test_private_property_with_access(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)

    ct = ContentType.objects.get_for_model(structure.dataset)
    representative = RepresentativeFactory(
        content_type=ct,
        object_id=structure.dataset.pk,
    )
    app.set_user(representative.user)

    resp = app.get(reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]))
    assert [prop.name for prop in resp.context["props"]] == ["id", "title"]

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "title"]), expect_errors=True
    )
    assert resp.status_code == 200


@pytest.mark.django_db
def test_private_comment(app: DjangoTestApp):
    user = UserFactory()
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,,comment,type,,,,,,public,,,,Public comment,\n"
        ",,,,,,comment,type,,,,,,private,,,,Private comment,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)

    response = app.get(reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]))

    assert response.status_code == HTTPStatus.OK
    comments = [comment for comment, _, _ in response.context["comments"]]
    assert len(comments) == 1  # Private comment is hidden;
    comment = comments[0]
    assert comment.is_public
    assert comment.body == "Public comment"


@pytest.mark.django_db
def test_private_comment_with_access(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,\n"
        ",,,,,,comment,type,,,,public,,,,,,Public comment,\n"
        ",,,,,,comment,type,,,,private,,,,,,Private comment,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)

    ct = ContentType.objects.get_for_model(structure.dataset)
    representative = RepresentativeFactory(
        content_type=ct,
        object_id=structure.dataset.pk,
    )
    app.set_user(representative.user)

    response = app.get(reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]))

    assert response.status_code == HTTPStatus.OK
    comments = [comment for comment, _, _ in response.context["comments"]]
    assert len(comments) == 2
    assert all(comment.is_public for comment in comments)
    assert sorted([comment.body for comment in comments]) == ["Private comment", "Public comment"]


@pytest.mark.django_db
def test_property_page_lists_the_comment_of_its_element(app: DjangoTestApp):
    """The comment is found through its element link alone (D-056): its legacy `Comment` link points to the dataset here."""
    app.set_user(UserFactory())
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,,comment,type,,,,,,public,,,,Property comment,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)
    Comment.objects.update(content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk)

    response = app.get(reverse("property-structure", args=[dataset.pk, version.pk, "Country", "id"]))

    assert response.status_code == HTTPStatus.OK
    comments = [comment for comment, _, _ in response.context["comments"]]
    assert [comment.body for comment in comments] == ["Property comment"]


def _open_model(name: str) -> list[dict]:
    """A model row with its key property, public (`open`), so a non-manager sees the model page."""
    return [
        {"model": name, "ref": "id"},
        {"property": "id", "type": "integer", "count": "5", "access": "open"},
    ]


@pytest.mark.django_db
def test_model_page_lists_the_comment_under_its_own_base_row_only(app: DjangoTestApp):
    """A model shows the comments under its base row (D-056), not those under another base row."""
    app.set_user(UserFactory(is_superuser=True))
    name = _name("model-page-base-comments")
    dataset = _dataset(name)
    csv = _csv(
        name,
        rows=[
            *_open_model("A"),
            *_open_model("B"),
            {"base": "A", "ref": "id"},
            {"type": "comment", "ref": "comment-a", "description": "Comment of A"},
            *_open_model("ChildA"),
            {"base": "B", "ref": "id"},
            {"type": "comment", "ref": "comment-b", "description": "Comment of B"},
            *_open_model("ChildB"),
        ],
    )
    version = _import(dataset, csv)
    Comment.objects.update(content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk)

    response = app.get(reverse("model-structure", args=[dataset.pk, version.pk, "ChildA"]))

    assert response.status_code == HTTPStatus.OK
    comments = [comment for comment, _, _ in response.context["comments"]]
    assert [comment.body for comment in comments] == ["Comment of A"]


@pytest.mark.django_db
def test_getall(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    with patch("vitrina.structure.services.requests.get") as mock_get:
        data = {
            "_data": [
                {"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "prop_1": "test 1", "prop_2": 1},
            ]
        }
        mock_get.return_value = Mock(content=json.dumps(data))
        resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, "TestModel"]))
        assert resp.context["tabs"] == {
            "http": {
                "name": "HTTP",
                "query": highlight(f"{SPINTA_SERVER_URL}/test/dataset/TestModel", TextLexer(), HtmlFormatter()),
            },
            "httpie": {
                "name": "HTTPie",
                "query": highlight(
                    f'http GET "{SPINTA_SERVER_URL}/test/dataset/TestModel"', TextLexer(), HtmlFormatter()
                ),
            },
            "curl": {
                "name": "curl",
                "query": highlight(f'curl "{SPINTA_SERVER_URL}/test/dataset/TestModel"', TextLexer(), HtmlFormatter()),
            },
        }
        assert resp.context["response"] == highlight(
            json.dumps(
                {
                    "_data": [
                        {"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "prop_1": "test 1", "prop_2": 1},
                    ]
                },
                indent=2,
                ensure_ascii=False,
            ),
            JsonLexer(),
            HtmlFormatter(style=get_style_by_name("borland"), noclasses=True),
        )


@pytest.mark.django_db
def test_getall_with_query(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    with patch("vitrina.structure.services.requests.get") as mock_get:
        data = {
            "_data": [
                {"_id": "5bfd5a54-0ded-4803-9363-349f6e1b4523", "prop_2": 2},
            ]
        }
        mock_get.return_value = Mock(content=json.dumps(data))
        resp = app.get(
            "%s%s"
            % (reverse("getall-api", args=[dataset.pk, version.pk, "TestModel"]), "?select(_id,prop_2)&sort(-prop2)")
        )
        assert resp.context["tabs"] == {
            "http": {
                "name": "HTTP",
                "query": highlight(
                    f"{SPINTA_SERVER_URL}/test/dataset/TestModel?select(_id,prop_2)&sort(-prop2)",
                    TextLexer(),
                    HtmlFormatter(),
                ),
            },
            "httpie": {
                "name": "HTTPie",
                "query": highlight(
                    f'http GET "{SPINTA_SERVER_URL}/test/dataset/TestModel?select(_id,prop_2)&sort(-prop2)"',
                    TextLexer(),
                    HtmlFormatter(),
                ),
            },
            "curl": {
                "name": "curl",
                "query": highlight(
                    f'curl "{SPINTA_SERVER_URL}/test/dataset/TestModel?select(_id,prop_2)&sort(-prop2)"',
                    TextLexer(),
                    HtmlFormatter(),
                ),
            },
        }
        assert resp.context["response"] == highlight(
            json.dumps(
                {
                    "_data": [
                        {"_id": "5bfd5a54-0ded-4803-9363-349f6e1b4523", "prop_2": 2},
                    ]
                },
                indent=2,
                ensure_ascii=False,
            ),
            JsonLexer(),
            HtmlFormatter(style=get_style_by_name("borland"), noclasses=True),
        )


@pytest.mark.django_db
def test_getone(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    with patch("vitrina.structure.services.requests.get") as mock_get:
        data = {"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "prop_1": "test 1", "prop_2": 1}
        mock_get.return_value = Mock(content=json.dumps(data))
        resp = app.get(
            reverse("getone-api", args=[dataset.pk, version.pk, "TestModel", "c7d66fa2-a880-443d-8ab5-2ab7f9c79886"])
        )
        assert resp.context["tabs"] == {
            "http": {
                "name": "HTTP",
                "query": highlight(
                    f"{SPINTA_SERVER_URL}/test/dataset/TestModel/c7d66fa2-a880-443d-8ab5-2ab7f9c79886",
                    TextLexer(),
                    HtmlFormatter(),
                ),
            },
            "httpie": {
                "name": "HTTPie",
                "query": highlight(
                    f'http GET "{SPINTA_SERVER_URL}/test/dataset/TestModel/c7d66fa2-a880-443d-8ab5-2ab7f9c79886"',
                    TextLexer(),
                    HtmlFormatter(),
                ),
            },
            "curl": {
                "name": "curl",
                "query": highlight(
                    f'curl "{SPINTA_SERVER_URL}/test/dataset/TestModel/c7d66fa2-a880-443d-8ab5-2ab7f9c79886"',
                    TextLexer(),
                    HtmlFormatter(),
                ),
            },
        }
        assert resp.context["response"] == highlight(
            json.dumps(
                {"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "prop_1": "test 1", "prop_2": 1},
                indent=2,
                ensure_ascii=False,
            ),
            JsonLexer(),
            HtmlFormatter(style=get_style_by_name("borland"), noclasses=True),
        )


@pytest.mark.django_db
def test_changes(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    with patch("vitrina.structure.services.requests.get") as mock_get:
        data = {
            "_data": [{"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "_op": "insert", "prop_1": "test 1", "prop_2": 1}]
        }
        mock_get.return_value = Mock(content=json.dumps(data))
        resp = app.get(reverse("changes-api", args=[dataset.pk, version.pk, "TestModel"]))
        assert resp.context["tabs"] == {
            "http": {
                "name": "HTTP",
                "query": highlight(
                    f"{SPINTA_SERVER_URL}/test/dataset/TestModel/:changes", TextLexer(), HtmlFormatter()
                ),
            },
            "httpie": {
                "name": "HTTPie",
                "query": highlight(
                    f'http GET "{SPINTA_SERVER_URL}/test/dataset/TestModel/:changes"', TextLexer(), HtmlFormatter()
                ),
            },
            "curl": {
                "name": "curl",
                "query": highlight(
                    f'curl "{SPINTA_SERVER_URL}/test/dataset/TestModel/:changes"', TextLexer(), HtmlFormatter()
                ),
            },
        }
        assert resp.context["response"] == highlight(
            json.dumps(
                {
                    "_data": [
                        {
                            "_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886",
                            "_op": "insert",
                            "prop_1": "test 1",
                            "prop_2": 1,
                        },
                    ]
                },
                indent=2,
                ensure_ascii=False,
            ),
            JsonLexer(),
            HtmlFormatter(style=get_style_by_name("borland"), noclasses=True),
        )


@pytest.mark.django_db
def test_api_tab_from_model_data(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    resp = app.get(reverse("model-data", args=[dataset.pk, version.pk, "TestModel"]))
    resp = resp.click(linkid="api_tab")
    assert resp.request.path == reverse("getall-api", args=[dataset.pk, version.pk, "TestModel"])


@pytest.mark.django_db
def test_api_tab_from_model_data_with_query(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    resp = app.get("%s%s" % (reverse("model-data", args=[dataset.pk, version.pk, "TestModel"]), "?select(prop)"))
    resp = resp.click(linkid="api_tab")
    assert resp.request.path_qs == "%s%s" % (
        reverse("getall-api", args=[dataset.pk, version.pk, "TestModel"]),
        "?select(prop)",
    )


@pytest.mark.django_db
def test_api_tab_from_object_data(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    _id = str(uuid.uuid4())
    resp = app.get(reverse("object-data", args=[dataset.pk, version.pk, "TestModel", _id]))
    resp = resp.click(linkid="api_tab")
    assert resp.request.path == reverse("getone-api", args=[dataset.pk, version.pk, "TestModel", _id])


@pytest.mark.django_db
def test_data_tab_from_getone(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    _id = str(uuid.uuid4())
    resp = app.get(reverse("getone-api", args=[dataset.pk, version.pk, "TestModel", _id]))
    resp = resp.click(linkid="data_tab")
    assert resp.request.path == reverse("object-data", args=[dataset.pk, version.pk, "TestModel", _id])


@pytest.mark.django_db
def test_data_tab_from_getall(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    resp = app.get(reverse("getall-api", args=[dataset.pk, version.pk, "TestModel"]))
    resp = resp.click(linkid="data_tab")
    assert resp.request.path == reverse("model-data", args=[dataset.pk, version.pk, "TestModel"])


@pytest.mark.django_db
def test_data_tab_from_getall_with_query(app: DjangoTestApp):
    version = VersionFactory()
    _data_model(version, [("prop", "string")])
    dataset = version.dataset

    resp = app.get("%s%s" % (reverse("getall-api", args=[dataset.pk, version.pk, "TestModel"]), "?select(prop)"))
    resp = resp.click(linkid="data_tab")
    assert resp.request.path_qs == "%s%s" % (
        reverse("model-data", args=[dataset.pk, version.pk, "TestModel"]),
        "?select(prop)",
    )


def _first_enum_item_uuid(version) -> str:
    """The uuid of the first enum item of `version` in index order (the first `Metadata` row of an item, before 35-1-17)."""
    return (
        VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(EnumItemElement), current_id__isnull=False
        )
        .order_by("index")
        .first()
        .uuid
    )


def _enum_item_values(version, prop) -> tuple:
    """The only item of the enum of `prop` in `version`: its version pk, and its element values (D-072)."""
    [item] = EnumItem.objects.filter(
        enum__content_type=ContentType.objects.get_for_model(prop), enum__object_id=prop.pk
    )
    element = VersionElement.objects.get(version=version, uuid=item.element_uuid, current_id__isnull=False).current
    return (
        item.metadata_version_id,
        element.prepare,
        element.source,
        element.access,
        element.safe_translation_getter("title", any_language=True),
        element.safe_translation_getter("description", any_language=True),
    )


@pytest.mark.django_db
def test_property_enum_item_create__string(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="string",
        metadata_version=version,
    )

    mirror_legacy_structure(version)
    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, model.name, prop.name])).forms["enum-form"]
    form["value"] = "test"
    form["source"] = "TEST"
    form["access"] = Metadata.OPEN
    form["title"] = "Test value"
    form["description"] = "For testing"
    resp = form.submit()

    assert resp.url == prop.get_absolute_url()
    assert Enum.objects.filter(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk).count() == 1
    assert _enum_item_values(version, prop) == (version.pk, "test", "TEST", "open", "Test value", "For testing")


@pytest.mark.django_db
def test_property_enum_item_create__enum_name_is_empty(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="string",
        metadata_version=version,
    )

    mirror_legacy_structure(version)
    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, model.name, prop.name])).forms["enum-form"]
    form["value"] = "test"
    form["source"] = "TEST"
    form["access"] = Metadata.OPEN
    form.submit()

    enum = Enum.objects.get(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk)
    assert enum.name == ""


@pytest.mark.django_db
@pytest.mark.parametrize("integer_value", [-1, 0, 1])
def test_property_enum_item_create__integer(app: DjangoTestApp, integer_value: int):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="integer",
        metadata_version=version,
    )

    mirror_legacy_structure(version)
    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, model.name, prop.name])).forms["enum-form"]
    form["value"] = integer_value
    form["source"] = "TEST"
    form["access"] = Metadata.OPEN
    form["title"] = "Test value"
    form["description"] = "For testing"
    resp = form.submit()

    assert resp.url == prop.get_absolute_url()
    assert Enum.objects.filter(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk).count() == 1
    assert _enum_item_values(version, prop) == (
        version.pk,
        str(integer_value),
        "TEST",
        "open",
        "Test value",
        "For testing",
    )
    assert Version.objects.get_for_object(prop).count() == 1
    assert Version.objects.get_for_object(prop).first().revision.user == user


@pytest.mark.django_db
def test_property_enum_item_update(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = _enum_import("enum-view-update", prop_cells={"type": "integer"}, items=(UPDATE_ITEM,), keep_metadata=True)
    model, prop = _routed(version)
    dataset = version.dataset
    item_uuid = _uuid_of(version, EnumItemElement, prepare="1")

    form = app.get(reverse("enum-update", args=[dataset.pk, version.pk, model.name, prop.name, item_uuid])).forms[
        "enum-form"
    ]
    form["access"] = Metadata.PUBLIC
    form["title"] = "Test value (updated)"
    resp = form.submit()

    assert resp.url == prop.get_absolute_url()
    assert Enum.objects.filter(content_type=ContentType.objects.get_for_model(prop), object_id=prop.pk).count() == 1
    assert _enum_item_values(version, prop) == (
        version.pk,
        "1",
        "TEST",
        "public",
        "Test value (updated)",
        "For testing",
    )
    assert Version.objects.get_for_object(prop).count() == 1
    assert Version.objects.get_for_object(prop).first().revision.user == user


@pytest.mark.django_db
def test_property_enum_item_delete(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = _enum_import("enum-view-delete", prop_cells={"type": "integer"}, items=(UPDATE_ITEM,), keep_metadata=True)
    model, prop = _routed(version)
    dataset = version.dataset
    item_uuid = _uuid_of(version, EnumItemElement, prepare="1")
    enum_item = EnumItem.objects.get(enum__object_id=prop.pk, element_uuid=item_uuid)

    resp = app.post(reverse("enum-delete", args=[dataset.pk, version.pk, model.name, prop.name, item_uuid]))

    assert resp.url == prop.get_absolute_url()
    assert EnumItem.objects.filter(pk=enum_item.pk).count() == 0
    assert not VersionElement.objects.filter(version=version, uuid=item_uuid, current_id__isnull=False).exists()
    assert Version.objects.get_for_object(prop).count() == 1
    assert Version.objects.get_for_object(prop).first().revision.user == user


@pytest.mark.django_db
def test_property_enum_item_delete_in_pre_released_property(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = _enum_import(
        "enum-view-released", prop_cells={"type": "integer"}, items=(UPDATE_ITEM,), keep_metadata=True
    )
    version.status = VersionStatus.PRE_RELEASE
    version.draft = False
    version.save()
    model, prop = _routed(version)
    dataset = version.dataset
    item_uuid = _uuid_of(version, EnumItemElement, prepare="1")
    enum_item = EnumItem.objects.get(enum__object_id=prop.pk, element_uuid=item_uuid)

    response = app.post(
        reverse("enum-delete", args=[dataset.pk, version.pk, model.name, prop.name, item_uuid]), expect_errors=True
    )

    assert response.status_code == 302
    assert response.location == prop.get_absolute_url()
    assert EnumItem.objects.filter(pk=enum_item.pk).count() == 1
    assert VersionElement.objects.filter(version=version, uuid=item_uuid, current_id__isnull=False).exists()


@pytest.mark.django_db
def test_model_create_with_lowercase_first_name_letter(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    dataset = DatasetFactory()

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "invalidName"
    resp = form.submit()
    assert list(resp.context["form"].errors.values()) == [
        ["Pirmas kodinio pavadinimo simbolis turi būti didžioji raidė."]
    ]


@pytest.mark.django_db
def test_model_create_visibility_choices_restricted_for_open_data_representative(app: DjangoTestApp):
    organization = OrganizationFactory()
    user = UserFactory()
    dataset = DatasetFactory(organization=organization)

    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
        user=user,
        role=Representative.OPEN_DATA_MANAGER,
    )
    app.set_user(user)

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    visibility_values = [option[0] for option in form["visibility"].options]

    assert "0" not in visibility_values
    assert "1" not in visibility_values
    assert "2" in visibility_values
    assert "3" in visibility_values


@pytest.mark.django_db
def test_model_create_visibility_choices_not_restricted_for_resource_manager(app: DjangoTestApp):
    organization = OrganizationFactory()
    user = UserFactory()
    dataset = DatasetFactory(organization=organization)

    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
        user=user,
        role=Representative.RESOURCE_MANAGER,
    )
    app.set_user(user)

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    visibility_values = [option[0] for option in form["visibility"].options]

    assert "0" in visibility_values
    assert "1" in visibility_values
    assert "2" in visibility_values
    assert "3" in visibility_values


@pytest.mark.django_db
def test_model_create_visibility_choices_restricted_for_open_data_representative_via_org_chain(app: DjangoTestApp):
    organization = OrganizationFactory()
    user_organization = OrganizationFactory()
    user = UserFactory()
    dataset = DatasetFactory(organization=organization)

    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(user_organization),
        object_id=user_organization.pk,
        user=user,
        role=Representative.OPEN_DATA_MANAGER,
    )
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
        organization=user_organization,
        role=Representative.OPEN_DATA_MANAGER,
    )
    app.set_user(user)

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    visibility_values = [option[0] for option in form["visibility"].options]

    assert "0" not in visibility_values
    assert "1" not in visibility_values
    assert "2" in visibility_values
    assert "3" in visibility_values


@pytest.mark.parametrize("status", [s for s in VersionStatus.values if s != VersionStatus.DRAFT])
@pytest.mark.django_db
def test_model_create_with_in_not_draft_version(app: DjangoTestApp, status: str):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    version = VersionFactory(status=status)
    dataset = version.dataset
    form = app.get(reverse("model-create", args=[dataset.pk, version.pk]), expect_errors=True)
    assert form.status_code == 302
    assert form.location == dataset.get_absolute_url()


@pytest.mark.django_db
def test_model_create_with_number_as_first_name_letter(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    dataset = DatasetFactory()

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "1nvalidName"
    resp = form.submit()
    assert list(resp.context["form"].errors.values()) == [
        ["Pirmas kodinio pavadinimo simbolis turi būti didžioji raidė."]
    ]


@pytest.mark.django_db
def test_model_create_with_special_symbol_in_name(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    dataset = DatasetFactory()

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "Invalid_name1"
    resp = form.submit()
    assert list(resp.context["form"].errors.values()) == [
        ["Pavadinime gali būti didžiosos/mažosios raidės ir skaičiai, jokie kiti simboliai negalimi."]
    ]


@pytest.mark.django_db
def test_model_create_with_invalid_prepare(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    dataset = DatasetFactory()

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "Model"
    form["prepare"] = "sort(id)"
    resp = form.submit()
    assert list(resp.context["form"].errors.values()) == [
        ['Duomenų filtre nurodytas modelyje neegzistuojantis laukas: "id".']
    ]


@pytest.mark.django_db
def test_model_create_with_invalid_uri(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    dataset = DatasetFactory()

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "Model"
    form["uri"] = "dcat:invalid:format"
    resp = form.submit()
    assert list(resp.context["form"].errors.values()) == [['Nevalidus uri "dcat:invalid:format" formatas.']]


@pytest.mark.django_db
def test_model_create_with_invalid_uri_prefix(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    dataset = DatasetFactory()

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "Model"
    form["uri"] = "dcat:invalid"
    resp = form.submit()
    assert list(resp.context["form"].errors.values()) == [['Neatpažintas "dcat" prefiksas.']]


@pytest.mark.django_db
def test_model_create(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    dataset = DatasetFactory(metadata="test/dataset")
    version = metadata_of(dataset).first().metadata_version
    model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
    prefix = PrefixElement.objects.create(uuid="dcat-prefix", name="dcat", uri="http://www.w3.org/ns/dcat#")
    add_element(version, prefix, "dcat-prefix")

    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        uri="dcat:TestModel",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="integer",
        metadata_version=version,
    )
    mirror_legacy_structure(version)

    url = reverse("model-create", args=[dataset.pk, version.pk])
    revision_comment = RevisionComment(
        source=RevisionSource.VIEW,
        action="model-create",
        http_method="POST",
        path=url,
        args=(),
        kwargs={"pk": dataset.pk, "version_id": version.pk},
    )
    form = app.get(url).forms["model-form"]
    form["name"] = "Model"
    form["uri"] = "dcat:model"
    form["source"] = "MODEL"
    form["level"] = 3
    form["title"] = "Test model"
    form["description"] = "Model for testing"
    form["base"].force_value([model.element_uuid])
    form["base_level"] = 4
    form["base_ref"].force_value([prop.element_uuid])
    form["comment"] = "Added Model"
    resp = form.submit()

    new_model = dataset.model_set.exclude(pk=model.pk).first()
    assert resp.url == new_model.get_absolute_url()
    assert metadata_of(new_model).count() == 0  # no `Metadata` row for a model (35-1-16)
    assert new_model.metadata_version == version
    element = VersionElement.objects.get(version=version, uuid=new_model.element_uuid, current_id__isnull=False).current
    assert element.name == "test/dataset/Model"
    assert element.uri == "dcat:model"
    assert element.source == "MODEL"
    assert element.level_given == 3
    assert element.safe_translation_getter("title", any_language=True) == "Test model"
    assert element.safe_translation_getter("description", any_language=True) == "Model for testing"

    assert new_model.base.model == model
    assert new_model.base.property_list.count() == 1
    assert new_model.base.property_list.first().property == prop
    assert metadata_of(new_model.base).count() == 0  # no `Metadata` row for a base (35-1-17 unit 03)
    base_row = VersionElement.objects.get(version=version, uuid=new_model.base.element_uuid, current_id__isnull=False)
    assert base_row.current.name == "test/dataset/TestModel"
    assert base_row.current.level_given == 4
    assert base_row.current.ref == "prop"

    assert Version.objects.get_for_object(new_model).count() == 1
    version = Version.objects.get_for_object(new_model).select_related("revision").first()
    assert version.revision.comment == revision_comment.to_json()
    assert version.revision.user == user


@pytest.mark.django_db
def test_model_update(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    rows = [
        {"type": "prefix", "ref": "dcat", "uri": "http://www.w3.org/ns/dcat#"},
        *_model("TestModel", uri="dcat:TestModel"),
        {"property": "prop1", "type": "integer"},
        {"property": "prop2", "type": "integer"},
        *_model("BaseModel"),
    ]
    dataset = _dataset("test/dataset")
    version = _import(dataset, _csv("test/dataset", rows=rows, prefixes=0))
    model = _legacy_model_named(version, "test/dataset/TestModel")
    base_model = _legacy_model_named(version, "test/dataset/BaseModel")
    prop1 = _legacy_prop_named(version, model, "prop1")
    prop2 = _legacy_prop_named(version, model, "prop2")
    kwargs_dict = {"pk": dataset.pk, "version_id": version.pk, "model": model.name}
    url = reverse("model-update", kwargs=kwargs_dict)
    revision_comment = RevisionComment(
        source=RevisionSource.VIEW, action="model-update", http_method="POST", path=url, args=(), kwargs=kwargs_dict
    )
    form = app.get(url).forms["model-form"]
    form["name"] = "UpdatedModel"
    form["prepare"] = "sort(prop1)"
    form["ref"].force_value([prop2.element_uuid, prop1.element_uuid])
    form["base"].force_value([base_model.element_uuid])
    form["comment"] = "Updated Model"
    resp = form.submit()
    model.refresh_from_db()
    assert resp.url == model.get_absolute_url()
    assert metadata_of(model).count() == 0  # no `Metadata` row for a model (35-1-16)
    element = VersionElement.objects.get(version=version, uuid=model.element_uuid, current_id__isnull=False).current
    assert element.name == "test/dataset/UpdatedModel"
    assert element.prepare == "sort(prop1)"

    assert model.base.model == base_model
    assert metadata_of(model.base).count() == 0  # no `Metadata` row for a base (35-1-17 unit 03)
    base_row = VersionElement.objects.get(version=version, uuid=model.base.element_uuid, current_id__isnull=False)
    assert base_row.current.name == "test/dataset/BaseModel"
    assert base_row.current.ref == ""

    assert Version.objects.get_for_object(model).count() == 1
    version = Version.objects.get_for_object(model).select_related("revision").first()
    assert version.revision.comment == revision_comment.to_json()
    assert version.revision.user == user


def _legacy_model_named(version, name: str) -> Model:
    """The legacy model of `version` whose element row has the name `name`, found by its element key (D-065)."""
    rows = VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(ModelElement), current_id__isnull=False
    )
    key = next(row.uuid for row in rows if row.current.name == name)
    return Model.objects.get(metadata_version=version, element_uuid=key)


def _legacy_prop_named(version, model: Model, name: str) -> Property:
    """The legacy property `name` of `model`, found by its element key (D-065)."""
    key = _uuid_of(version, PropertyElement, name=name, model_uuid=model.element_uuid)
    return Property.objects.get(model=model, metadata_version=version, element_uuid=key)


def _param_resource_version(slug: str, *lines: dict):
    """A draft with the resource `case`, and its param `test` when `lines` are given (element rows, with legacy rows)."""
    rows = _resource_with_param("case", "test", *lines) if lines else [_resource("case")]
    return _import(_dataset(slug), _csv(slug, rows=rows))


def _resource(name: str) -> dict:
    return {"resource": name, "type": "xml", "source": f"https://example.com/{name}", "prepare": "http(body: xml)"}


def _resource_uuid(version) -> str:
    return VersionElement.objects.get(
        version=version,
        element_type=ContentType.objects.get_for_model(DistributionElement),
        current_id__isnull=False,
    ).uuid


def _param_lines_of(version, name: str) -> list:
    return param_lines(version, param_uuid(_resource_uuid(version), name))


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_MANAGER,
        Representative.RESOURCE_MANAGER,
    ],
)
def test_param_create_for_resource(app: DjangoTestApp, role: str):
    version = _param_resource_version("test/param-create-resource")
    dataset = version.dataset
    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        role=role,
    )
    app.set_user(representative.user)

    form = app.get(reverse("param-create", args=[dataset.pk, version.pk, "case"])).forms["param-form"]
    form["name"] = "test"
    form["prepare"] = "param"
    form["title"] = "Test param"
    form["source"] = "src"
    form["description"] = "Param for testing"
    resp = form.submit()

    distribution = DatasetDistribution.objects.get(metadata__uuid=_resource_uuid(version))
    assert resp.url == distribution.get_absolute_url()
    [line] = _param_lines_of(version, "test")
    assert (line.prepare, line.source, line.name) == ("param", "src", "test")
    assert line.safe_translation_getter("title", any_language=True) == "Test param"
    assert line.safe_translation_getter("description", any_language=True) == "Param for testing"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_COORDINATOR,
        Representative.RESOURCE_COORDINATOR,
    ],
)
def test_param_update(app: DjangoTestApp, role: str):
    version = _param_resource_version("test/param-update", {"prepare": "param", "title": "Test param"})
    dataset = version.dataset
    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        role=role,
    )
    app.set_user(representative.user)

    form = app.get(reverse("param-update", args=[dataset.pk, version.pk, "case", "test"])).forms["param-form"]
    form["title"] = "Updated test param"
    form.submit()

    [line] = _param_lines_of(version, "test")
    assert line.safe_translation_getter("title", any_language=True) == "Updated test param"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_MANAGER,
        Representative.RESOURCE_MANAGER,
    ],
)
def test_param_delete(app: DjangoTestApp, role: str):
    version = _param_resource_version("test/param-delete", {"prepare": "param"})
    dataset = version.dataset
    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        role=role,
    )
    app.set_user(representative.user)

    resp = app.post(reverse("param-delete", args=[dataset.pk, version.pk, "case", "test"]))

    assert resp.status_code == 302
    assert _param_lines_of(version, "test") == []


@pytest.mark.django_db
def test_param_update_shows_the_lines_of_the_param_in_order(app: DjangoTestApp):
    rows = _resource_with_param("case", "result", {"prepare": '"ONE"'}, {"prepare": '"TWO"'}, {"prepare": '"THREE"'})
    dataset = _dataset("test/param-lines")
    version = _import(dataset, _csv("test/param-lines", rows=rows))
    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        role=Representative.OPEN_DATA_MANAGER,
    )
    app.set_user(representative.user)

    form = app.get(reverse("param-update", args=[dataset.pk, version.pk, "case", "result"])).forms["param-form"]

    assert form["prepare"].value == '"ONE"\n"TWO"\n"THREE"'


@pytest.mark.parametrize("status", [s for s in VersionStatus.values if s != VersionStatus.DRAFT])
@pytest.mark.django_db
def test_new_version_when_chosen_version_not_draft(app: DjangoTestApp, status: str):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    version = VersionFactory(status=status)
    form = app.get(reverse("version-create", args=[version.dataset.pk, version.pk]), expect_errors=True)
    assert form.status_code == 302
    assert form.location == version.dataset.get_absolute_url()


@pytest.mark.django_db
def test_structure_tab_with_non_public_dataset_without_access(app: DjangoTestApp):
    dataset = DatasetFactory(is_public=False)
    user = UserFactory()
    app.set_user(user)
    response = app.get(reverse("dataset-structure-no-version", args=[dataset.pk])).follow(expect_errors=True)
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_MANAGER,
        Representative.RESOURCE_MANAGER,
    ],
)
def test_structure_tab_with_non_public_dataset_with_access(app: DjangoTestApp, role: str):
    dataset = DatasetFactory(is_public=False)
    user = UserFactory()
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        user=user,
        role=role,
    )
    app.set_user(user)
    response = app.get(reverse("dataset-structure-no-version", args=[dataset.pk])).follow()
    assert response.context["dataset"] == dataset


@pytest.mark.django_db
def test_version_list_with_non_public_dataset_without_access(app: DjangoTestApp):
    dataset = DatasetFactory(is_public=False)
    VersionFactory(dataset=dataset)
    user = UserFactory()
    app.set_user(user)
    response = app.get(reverse("version-list", args=[dataset.pk]), expect_errors=True)
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_MANAGER,
        Representative.RESOURCE_MANAGER,
    ],
)
def test_version_list_with_non_public_dataset_with_access(app: DjangoTestApp, role: str):
    dataset = DatasetFactory(is_public=False)
    VersionFactory(dataset=dataset)
    user = UserFactory()
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk, user=user, role=role
    )
    app.set_user(user)
    response = app.get(reverse("version-list", args=[dataset.pk]))
    assert list(response.context["versions"]) == []  # Version that gets created is Draft which is not displayed


@pytest.mark.django_db
def test_version_detail_with_non_public_dataset_without_access(app: DjangoTestApp):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    user = UserFactory()
    app.set_user(user)
    response = app.get(reverse("version-detail", args=[dataset.pk, version.pk]), expect_errors=True)
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_MANAGER,
        Representative.RESOURCE_MANAGER,
    ],
)
def test_version_detail_with_non_public_dataset_with_access(app: DjangoTestApp, role: str):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    user = UserFactory()
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk, user=user, role=role
    )
    app.set_user(user)
    response = app.get(reverse("version-detail", args=[dataset.pk, version.pk]))
    assert response.context["version"] == version


@pytest.mark.django_db
def test_model_structure_with_non_public_dataset_without_access(app: DjangoTestApp):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    _element_model(version)
    user = UserFactory()
    app.set_user(user)
    response = app.get(_structure_model_page(version), expect_errors=True)
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_MANAGER,
        Representative.RESOURCE_MANAGER,
    ],
)
def test_model_structure_with_non_public_dataset_with_access(app: DjangoTestApp, role: str):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    _element_model(version)
    user = UserFactory()
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk, user=user, role=role
    )
    app.set_user(user)
    response = app.get(_structure_model_page(version))
    assert response.context["model"].name == "TestModel"


@pytest.mark.django_db
def test_property_structure_with_non_public_dataset_without_access(app: DjangoTestApp):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    _element_model(version)
    user = UserFactory()
    app.set_user(user)
    response = app.get(_structure_property_page(version), expect_errors=True)
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_MANAGER,
        Representative.RESOURCE_MANAGER,
    ],
)
def test_property_structure_with_non_public_dataset_with_access(app: DjangoTestApp, role: str):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    _element_model(version)
    user = UserFactory()
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk, user=user, role=role
    )
    app.set_user(user)
    response = app.get(_structure_property_page(version))
    assert response.context["prop"].name == "prop"


@pytest.mark.django_db
def test_model_data_with_non_public_dataset_without_access(app: DjangoTestApp):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    _data_model(version, [("prop", "string")])
    user = UserFactory()
    app.set_user(user)
    response = app.get(reverse("model-data", args=[dataset.pk, version.pk, "TestModel"]), expect_errors=True)
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_MANAGER,
        Representative.RESOURCE_MANAGER,
    ],
)
def test_model_data_with_non_public_dataset_with_access(app: DjangoTestApp, role: str):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    _data_model(version, [("prop", "string")])
    user = UserFactory()
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk, user=user, role=role
    )
    app.set_user(user)
    response = app.get(reverse("model-data", args=[dataset.pk, version.pk, "TestModel"]))
    assert response.context["model"].name == "TestModel"


@pytest.mark.django_db
def test_object_data_with_non_public_dataset_without_access(app: DjangoTestApp):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    _data_model(version, [("prop", "string")])
    user = UserFactory()
    app.set_user(user)
    response = app.get(
        reverse("object-data", args=[dataset.pk, version.pk, "TestModel", "123456789"]), expect_errors=True
    )
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_MANAGER,
        Representative.RESOURCE_MANAGER,
    ],
)
def test_object_data_with_non_public_dataset_with_access(app: DjangoTestApp, role: str):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    _data_model(version, [("prop", "string")])
    user = UserFactory()
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk, user=user, role=role
    )
    app.set_user(user)
    response = app.get(reverse("object-data", args=[dataset.pk, version.pk, "TestModel", "123456789"]))
    assert response.context["model"].name == "TestModel"


@pytest.mark.django_db
def test_api_with_non_public_dataset_without_access(app: DjangoTestApp):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    _data_model(version, [("prop", "string")])
    user = UserFactory()
    app.set_user(user)
    response = app.get(reverse("getall-api", args=[dataset.pk, version.pk, "TestModel"]), expect_errors=True)
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role",
    [
        Representative.OPEN_DATA_MANAGER,
        Representative.RESOURCE_MANAGER,
    ],
)
def test_api_with_non_public_dataset_with_access(app: DjangoTestApp, role: str):
    dataset = DatasetFactory(is_public=False)
    version = VersionFactory(dataset=dataset)
    _data_model(version, [("prop", "string")])
    user = UserFactory()
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(dataset), object_id=dataset.pk, user=user, role=role
    )
    app.set_user(user)
    response = app.get(reverse("getall-api", args=[dataset.pk, version.pk, "TestModel"]))
    assert response.context["model"].name == "TestModel"


@pytest.mark.django_db
def test_visibility_without_access(app: DjangoTestApp):
    user = UserFactory()
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,private,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,City,,,,,,,,protected,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,Province,,,,,,,,package,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,,number,string,,,,5,,package,open,dct:number,,,,\n"
        ",,,,State,,,,,,,,public,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,,number,string,,,,5,,package,open,dct:number,,,,\n"
        ",,,,,residence,string,,,,5,,public,open,dct:residence,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)

    resp = app.get(reverse("dataset-structure", args=[structure.dataset.pk, version.pk]))
    assert [row.full_name for row in resp.context["models"]] == [
        "datasets/gov/ivpk/adp/Province",
        "datasets/gov/ivpk/adp/State",
    ]

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "City"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "City", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "City", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "Province"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "number"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "State"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "number"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "residence"]),
        expect_errors=True,
    )
    assert resp.status_code == 200


@pytest.mark.django_db
def test_model_visibility_with_manager_access(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,private,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,City,,,,,,,,protected,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,Province,,,,,,,,package,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,,number,string,,,,5,,package,open,dct:number,,,,\n"
        ",,,,State,,,,,,,,public,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,,number,string,,,,5,,package,open,dct:number,,,,\n"
        ",,,,,residence,string,,,,5,,public,open,dct:residence,,,,\n"
    )

    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)

    ct = ContentType.objects.get_for_model(structure.dataset)
    representative = RepresentativeFactory(
        content_type=ct, object_id=structure.dataset.pk, role=Representative.RESOURCE_MANAGER
    )
    app.set_user(representative.user)

    resp = app.get(reverse("dataset-structure", args=[structure.dataset.pk, version.pk]))
    assert [row.full_name for row in resp.context["models"]] == [
        "datasets/gov/ivpk/adp/City",
        "datasets/gov/ivpk/adp/Country",
        "datasets/gov/ivpk/adp/Province",
        "datasets/gov/ivpk/adp/State",
    ]
    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "City"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "City", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "City", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "Province"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "number"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "State"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "number"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "residence"]),
        expect_errors=True,
    )
    assert resp.status_code == 200


@pytest.mark.django_db
def test_model_visibility_with_open_data_representative_access(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,private,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,City,,,,,,,,protected,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,Province,,,,,,,,package,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,,number,string,,,,5,,package,open,dct:number,,,,\n"
        ",,,,State,,,,,,,,public,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,,number,string,,,,5,,package,open,dct:number,,,,\n"
        ",,,,,residence,string,,,,5,,public,open,dct:residence,,,,\n"
    )
    organization = OrganizationFactory(kind=Organization.GOV)
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.organization = organization
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)
    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(structure.dataset.organization),
        object_id=structure.dataset.organization.pk,
        role=Representative.OPEN_DATA_MANAGER,
    )
    app.set_user(representative.user)

    resp = app.get(reverse("dataset-structure", args=[structure.dataset.pk, version.pk]))
    assert [row.full_name for row in resp.context["models"]] == [
        "datasets/gov/ivpk/adp/Province",
        "datasets/gov/ivpk/adp/State",
    ]
    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "City"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "City", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "City", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "Province"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "number"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "State"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 403

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "number"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "residence"]),
        expect_errors=True,
    )
    assert resp.status_code == 200


@pytest.mark.django_db
def test_model_visibility_with_information_system_representative_access(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,private,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,City,,,,,,,,protected,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,Province,,,,,,,,package,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,,number,string,,,,5,,package,open,dct:number,,,,\n"
        ",,,,State,,,,,,,,public,,,,,,\n"
        ",,,,,id,integer,,,,5,,private,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,protected,open,dct:title,,,,\n"
        ",,,,,number,string,,,,5,,package,open,dct:number,,,,\n"
        ",,,,,residence,string,,,,5,,public,open,dct:residence,,,,\n"
    )
    organization = OrganizationFactory(kind=Organization.GOV)
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.organization = organization
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)

    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(structure.dataset.organization),
        object_id=structure.dataset.organization.pk,
        role=Representative.RESOURCE_MANAGER,
    )
    app.set_user(representative.user)

    resp = app.get(reverse("dataset-structure", args=[structure.dataset.pk, version.pk]))
    assert [row.full_name for row in resp.context["models"]] == [
        "datasets/gov/ivpk/adp/City",
        "datasets/gov/ivpk/adp/Country",
        "datasets/gov/ivpk/adp/Province",
        "datasets/gov/ivpk/adp/State",
    ]
    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "City"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "City", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "City", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "Province"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Province", "number"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("model-structure", args=[structure.dataset.pk, version.pk, "State"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "id"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "title"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "number"]),
        expect_errors=True,
    )
    assert resp.status_code == 200

    resp = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "State", "residence"]),
        expect_errors=True,
    )
    assert resp.status_code == 200


@pytest.mark.django_db
def test_model_create_with_public_visibility_without_uri_with_error(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    dataset = DatasetFactory()

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "Test"
    form["visibility"] = Metadata.VISIBILITY_PUBLIC
    resp = form.submit()
    assert list(resp.context["form"].errors.values()) == [
        ["Stulpelis 'Klasė' turi būti užpildytas pasirenkant šį metaduomenų matomumo lygį."]
    ]


@pytest.mark.django_db
def test_property_create__ref_with_composite_key(app: DjangoTestApp):
    # Arrange
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = VersionFactory()
    dataset = version.dataset

    model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    add_model(version, model.element_uuid, "test/dataset/TestModel", uri="dcat:TestModel")

    # The model being referenced via `ref`
    ref_model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-2")
    MetadataFactory(
        uuid="m-2",
        content_type=ContentType.objects.get_for_model(ref_model),
        object_id=ref_model.pk,
        dataset=dataset,
        name="test/dataset/RefModel",
        metadata_version=version,
    )

    # Two properties on the `ref` model to use as composite key
    ref_property_1 = PropertyFactory(model=ref_model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(ref_property_1),
        object_id=ref_property_1.pk,
        dataset=dataset,
        name="id",
        metadata_version=version,
    )
    ref_property_2 = PropertyFactory(model=ref_model, metadata_version=version, element_uuid="p-2")
    MetadataFactory(
        uuid="p-2",
        content_type=ContentType.objects.get_for_model(ref_property_2),
        object_id=ref_property_2.pk,
        dataset=dataset,
        name="name",
        metadata_version=version,
    )

    # The reference model and its keys, as element rows (spec 6.2).
    add_model(version, "m-2", "test/dataset/RefModel")
    add_property(version, "p-1", "m-2", "id")
    add_property(version, "p-2", "m-2", "name")
    # Act
    form = app.get(reverse("property-create", args=[dataset.pk, version.pk, model.name])).forms["property-form"]

    form["name"] = "ref_field"
    form["type"] = "ref"
    # Select2 fields load options dynamically via AJAX, so webtest cannot see
    # any options in the rendered HTML. force_value() bypasses option validation
    # and sets the value directly, skipping the "Option not found" error.
    form["ref"].force_value(ref_model.element_uuid)
    form["ref_props"].force_value([ref_property_1.element_uuid, ref_property_2.element_uuid])

    response = form.submit().follow()

    # Assert
    assert response.status_code == HTTPStatus.OK
    # Check PropertyList entries were created
    property = Property.objects.get(model=model)
    property_list = PropertyList.objects.filter(
        content_type=ContentType.objects.get_for_model(Property),
        object_id=property.pk,
    ).order_by("order")

    assert property_list.count() == 2
    assert list(property_list.values_list("property", "order")) == [(ref_property_1.pk, 1), (ref_property_2.pk, 2)]


@pytest.mark.django_db
def test_property_create_with_in_released_version(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = VersionFactory(status=VersionStatus.PRE_RELEASE)
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        visibility=Metadata.PRIVATE,
        metadata_version=version,
    )
    mirror_legacy_structure(version)
    form = app.get(reverse("property-create", args=[dataset.pk, version.pk, model.name]), expect_errors=True)
    assert form.status_code == 302
    assert form.location == model.get_absolute_url()


@pytest.mark.django_db
def test_property_create_visibility_choices_restricted_for_open_data_representative(app: DjangoTestApp):
    organization = OrganizationFactory()
    user = UserFactory()
    dataset = DatasetFactory(organization=organization)
    version = VersionFactory(dataset=dataset)
    model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    model.refresh_from_db()

    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
        user=user,
        role=Representative.OPEN_DATA_MANAGER,
    )
    app.set_user(user)

    mirror_legacy_structure(version)
    form = app.get(reverse("property-create", args=[dataset.pk, version.pk, model.name])).forms["property-form"]
    visibility_values = [option[0] for option in form["visibility"].options]

    assert "0" not in visibility_values
    assert "1" not in visibility_values
    assert "2" in visibility_values
    assert "3" in visibility_values


@pytest.mark.django_db
def test_property_create_visibility_choices_not_restricted_for_resource_manager(app: DjangoTestApp):
    organization = OrganizationFactory()
    user = UserFactory()
    dataset = DatasetFactory(organization=organization)
    version = VersionFactory(dataset=dataset)
    model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    model.refresh_from_db()

    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
        user=user,
        role=Representative.RESOURCE_MANAGER,
    )
    app.set_user(user)

    mirror_legacy_structure(version)
    form = app.get(reverse("property-create", args=[dataset.pk, version.pk, model.name])).forms["property-form"]
    visibility_values = [option[0] for option in form["visibility"].options]

    assert "0" in visibility_values
    assert "1" in visibility_values
    assert "2" in visibility_values
    assert "3" in visibility_values


@pytest.mark.django_db
def test_property_create_visibility_choices_restricted_for_open_data_representative_via_org_chain(app: DjangoTestApp):
    organization = OrganizationFactory()
    user_organization = OrganizationFactory()
    user = UserFactory()
    dataset = DatasetFactory(organization=organization)
    version = VersionFactory(dataset=dataset)
    model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    model.refresh_from_db()

    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(user_organization),
        object_id=user_organization.pk,
        user=user,
        role=Representative.OPEN_DATA_MANAGER,
    )
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
        organization=user_organization,
        role=Representative.OPEN_DATA_MANAGER,
    )
    app.set_user(user)

    mirror_legacy_structure(version)
    form = app.get(reverse("property-create", args=[dataset.pk, version.pk, model.name])).forms["property-form"]
    visibility_values = [option[0] for option in form["visibility"].options]

    assert "0" not in visibility_values
    assert "1" not in visibility_values
    assert "2" in visibility_values
    assert "3" in visibility_values


@pytest.mark.django_db
def test_property_create__higher_visibility_with_error(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = _import(_dataset("test/dataset"), _csv("test/dataset", rows=_model("TestModel", visibility="private")))
    model = _legacy_model_named(version, "test/dataset/TestModel")
    dataset = version.dataset
    form = app.get(reverse("property-create", args=[dataset.pk, version.pk, model.name])).forms["property-form"]
    form["name"] = "property"
    form["access"] = Metadata.OPEN
    form["visibility"] = Metadata.PROTECTED
    form["type"] = "any"
    resp = form.submit()
    assert list(resp.context["form"].errors.values()) == [
        ["Metaduomenų matomumas 'protected' negali būti didesnis nei duomenų modelio matomumas 'private'."]
    ]


@pytest.mark.django_db
def test_property_enum_item_create__higher_visibility_with_error(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = _enum_import(
        "enum-vis-prop-view",
        prop_cells={"type": "integer", "visibility": "private"},
        items=(PLAIN_ITEM,),
        keep_metadata=True,
    )
    model, prop = _routed(version)
    dataset = version.dataset

    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, model.name, prop.name])).forms["enum-form"]
    form["value"] = 2
    form["source"] = 2
    form["access"] = Metadata.OPEN
    form["title"] = "Test value"
    form["description"] = "For testing"
    form["visibility"] = Metadata.PROTECTED
    resp = form.submit()
    assert list(resp.context["form"].errors.values()) == [
        ["Metaduomenų matomumas 'protected' negali būti didesnis nei duomenų lauko matomumas 'private'."]
    ]


@pytest.mark.django_db
def test_enum_create_visibility_choices_restricted_for_open_data_representative(app: DjangoTestApp):
    organization = OrganizationFactory()
    user = UserFactory()
    dataset = DatasetFactory(organization=organization)
    version = VersionFactory(dataset=dataset)
    model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    model.refresh_from_db()
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="integer",
        metadata_version=version,
    )
    prop.refresh_from_db()

    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
        user=user,
        role=Representative.OPEN_DATA_MANAGER,
    )
    app.set_user(user)

    mirror_legacy_structure(version)
    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, model.name, prop.name])).forms["enum-form"]
    visibility_values = [option[0] for option in form["visibility"].options]

    assert "0" not in visibility_values
    assert "1" not in visibility_values
    assert "2" in visibility_values
    assert "3" in visibility_values


@pytest.mark.django_db
def test_enum_create_visibility_choices_not_restricted_for_resource_manager(app: DjangoTestApp):
    organization = OrganizationFactory()
    user = UserFactory()
    dataset = DatasetFactory(organization=organization)
    version = VersionFactory(dataset=dataset)
    model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    model.refresh_from_db()
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="integer",
        metadata_version=version,
    )
    prop.refresh_from_db()

    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
        user=user,
        role=Representative.RESOURCE_MANAGER,
    )
    app.set_user(user)

    mirror_legacy_structure(version)
    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, model.name, prop.name])).forms["enum-form"]
    visibility_values = [option[0] for option in form["visibility"].options]

    assert "0" in visibility_values
    assert "1" in visibility_values
    assert "2" in visibility_values
    assert "3" in visibility_values


@pytest.mark.django_db
def test_enum_create_visibility_choices_restricted_for_open_data_representative_via_org_chain(app: DjangoTestApp):
    organization = OrganizationFactory()
    user_organization = OrganizationFactory()
    user = UserFactory()
    dataset = DatasetFactory(organization=organization)
    version = VersionFactory(dataset=dataset)
    model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    model.refresh_from_db()
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="integer",
        metadata_version=version,
    )
    prop.refresh_from_db()

    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(user_organization),
        object_id=user_organization.pk,
        user=user,
        role=Representative.OPEN_DATA_MANAGER,
    )
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
        organization=user_organization,
        role=Representative.OPEN_DATA_MANAGER,
    )
    app.set_user(user)

    mirror_legacy_structure(version)
    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, model.name, prop.name])).forms["enum-form"]
    visibility_values = [option[0] for option in form["visibility"].options]

    assert "0" not in visibility_values
    assert "1" not in visibility_values
    assert "2" in visibility_values
    assert "3" in visibility_values


@pytest.mark.django_db
def test_property_enum_create_with_in_released_version(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = VersionFactory(status=VersionStatus.PRE_RELEASE)
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        visibility=Metadata.PRIVATE,
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type="integer",
        metadata_version=version,
    )
    mirror_legacy_structure(version)
    resp = app.get(
        reverse("enum-create", args=[dataset.pk, version.pk, model.name, prop.name]),
    )
    assert resp.status_code == 302
    assert resp.location == prop.get_absolute_url()


@pytest.mark.django_db
def test_property_enum_item_create__higher_visibility_then_model_with_error(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = _enum_import(
        "enum-vis-model-view",
        prop_cells={"type": "integer"},
        model_cells={"visibility": "private"},
        items=(PLAIN_ITEM,),
        keep_metadata=True,
    )
    model, prop = _routed(version)
    dataset = version.dataset

    form = app.get(reverse("enum-create", args=[dataset.pk, version.pk, model.name, prop.name])).forms["enum-form"]
    form["value"] = 2
    form["source"] = 2
    form["access"] = Metadata.OPEN
    form["title"] = "Test value"
    form["description"] = "For testing"
    form["visibility"] = Metadata.PROTECTED
    resp = form.submit()
    assert list(resp.context["form"].errors.values()) == [
        ["Metaduomenų matomumas 'protected' negali būti didesnis nei duomenų modelio matomumas 'private'."]
    ]


# Not all types tested. Only a few of them
@pytest.mark.django_db
@pytest.mark.parametrize("not_allowed_type", ["date", "geometry", "object"])
def test_property_enum_item_create__not_allowed_for_types_that_have_no_type_checker_class(
    app: DjangoTestApp, not_allowed_type: str
):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = VersionFactory()
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    dataset = version.dataset
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        visibility=Metadata.PRIVATE,
        metadata_version=version,
    )
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(dataset),
        object_id=dataset.pk,
        dataset=dataset,
        name="test/dataset",
        metadata_version=version,
    )
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=dataset,
        name="prop",
        type=not_allowed_type,
        metadata_version=version,
    )
    mirror_legacy_structure(version)
    response = app.get(
        reverse("enum-create", args=[dataset.pk, version.pk, model.name, prop.name]),
    )

    assert response.status_code == 302
    assert response.url == prop.get_absolute_url()


@pytest.mark.django_db
def test_manifest_export_openapi(app: DjangoTestApp):
    """Test OpenAPI manifest export returns valid spec with correct metadata, schemas, tags, and paths."""
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,public,,,,,,\n"
        ",,,,,id,integer,,,,5,,public,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(metadata="datasets/gov/ivpk/adp"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure, metadata_of(structure.dataset).first().metadata_version)
    version.external_version = "1.0.0"
    version.save()

    ct = ContentType.objects.get_for_model(structure.dataset)
    representative = RepresentativeFactory(
        content_type=ct,
        object_id=structure.dataset.pk,
    )
    app.set_user(representative.user)
    resp = app.get(reverse("dataset-structure-export-openapi", args=[structure.dataset.pk, version.pk]))

    assert resp.status_code == 200
    assert resp.content_type == "application/json"

    openapi_spec = resp.json

    expected_keys = ["openapi", "info", "externalDocs", "tags", "components", "paths"]
    assert list(openapi_spec.keys()) == expected_keys, "OpenAPI spec missing required top-level fields"

    info = openapi_spec["info"]
    assert info["description"] == f"{structure.dataset.title}\n\n{structure.dataset.description}"
    assert info["version"] == "1.0.0", "API version should be 1.0.0"
    schemas = set(openapi_spec["components"]["schemas"].keys())
    expected_schemas = {
        "Country",
        "CountryCollection",
    }
    assert expected_schemas <= schemas, f"Missing required schemas: {expected_schemas - schemas}"

    tag_names = {tag["name"] for tag in openapi_spec["tags"]}
    expected_tags = {"utility", "Country"}
    assert tag_names == expected_tags, f"Tags mismatch. Expected: {expected_tags}, Got: {tag_names}"

    expected_paths = {
        "/datasets/gov/ivpk/adp/Country",
        "/datasets/gov/ivpk/adp/Country/{id}",
    }
    actual_paths = set(openapi_spec["paths"].keys())
    assert actual_paths == expected_paths, (
        f"Paths mismatch. Missing: {expected_paths - actual_paths}, Extra: {actual_paths - expected_paths}"
    )


@pytest.mark.django_db
@pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
def test_manifest_export_openapi_with_dependent_models(app: DjangoTestApp):
    """Test OpenAPI manifest export returns valid spec with correct metadata, schemas, tags, and paths."""

    city_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/test/city,,,,,,,,,,,,,,,,,\n"
        ",,,,City,,,id,,,,,public,,,,,,\n"
        ",,,,,id,integer,,,,5,,public,private,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
    )
    city_structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=city_manifest)),
        dataset=DatasetFactory(
            organization=OrganizationFactory(whitelisted_names=["datasets/gov/test/"]),
            metadata="datasets/gov/test/city",
        ),
    )
    city_structure.dataset.current_structure = city_structure
    city_structure.dataset.save()
    import_structure(city_structure, metadata_of(city_structure.dataset).first().metadata_version)

    main_manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,public,,,,,,\n"
        ",,,,,id,integer,,,,5,,public,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
        ",,,,,city,ref,/datasets/gov/test/city/City,,,5,,public,private,dct:title,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=main_manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure, metadata_of(structure.dataset).first().metadata_version)

    ct = ContentType.objects.get_for_model(structure.dataset)
    representative = RepresentativeFactory(
        content_type=ct,
        object_id=structure.dataset.pk,
    )
    app.set_user(representative.user)
    resp = app.get(reverse("dataset-structure-export-openapi", args=[structure.dataset.pk, version.pk]))

    assert resp.status_code == 200
    assert resp.content_type == "application/json"

    openapi_spec = resp.json
    schemas = set(openapi_spec["components"]["schemas"].keys())
    assert "datasets_gov_test_city_City" in schemas, "City schema should be included in the spec"
    paths = openapi_spec["paths"]
    assert "datasets/gov/test/city/City" not in paths, "City should not be included in the paths"


@pytest.mark.django_db
def test_manifest_export_openapi_soap_params(app: DjangoTestApp):
    """Test OpenAPI manifest export returns valid spec with correct metadata, schemas, tags, and paths."""
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,rc_wsdl,,,,wsdl,,https://test-data.data.gov.lt/api/v1/rc/get-data/?wsdl,,,,,,,,,,\n"
        ",,get_data,,,,soap,,Get.GetPort.GetPort.GetData,wsdl(rc_wsdl),,,,,,,,,\n"
        ",,,,,,param,action_type,input/ActionType,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,public,,,,,,\n"
        ",,,,,id,integer,,,,5,,public,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(metadata="datasets/gov/ivpk/adp"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure)

    ct = ContentType.objects.get_for_model(structure.dataset)
    representative = RepresentativeFactory(
        content_type=ct,
        object_id=structure.dataset.pk,
    )
    app.set_user(representative.user)
    resp = app.get(reverse("dataset-structure-export-openapi", args=[structure.dataset.pk, version.pk]))

    assert resp.status_code == 200
    assert resp.content_type == "application/json"

    openapi_spec = resp.json

    expected_keys = ["openapi", "info", "externalDocs", "tags", "components", "paths"]
    assert list(openapi_spec.keys()) == expected_keys, "OpenAPI spec missing required top-level fields"


@pytest.mark.django_db
@pytest.mark.xfail(strict=True, reason="Spinta rejects the input, export answers 409 (task 54, section 4)")
def test_manifest_export_openapi_with_scopes(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,public,,,,,,\n"
        ",,,,,,scope,public,,open,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,public,open,dct:identifier,,Identifikatorius,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(metadata="datasets/gov/ivpk/adp"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure, metadata_of(structure.dataset).first().metadata_version)

    ct = ContentType.objects.get_for_model(structure.dataset)
    representative = RepresentativeFactory(content_type=ct, object_id=structure.dataset.pk)
    app.set_user(representative.user)
    resp = app.get(reverse("dataset-structure-export-openapi", args=[structure.dataset.pk, version.pk]))

    assert resp.status_code == HTTPStatus.OK
    assert resp.content_type == "application/json"

    openapi_spec = resp.json
    expected_keys = ["openapi", "info", "externalDocs", "tags", "components", "paths"]
    assert list(openapi_spec.keys()) == expected_keys

    model_paths = {
        "/datasets/gov/ivpk/adp/Country",
        "/datasets/gov/ivpk/adp/Country/{id}",
    }
    assert model_paths <= set(openapi_spec["paths"].keys())


@pytest.mark.django_db
def test_manifest_export_openapi_empty_visibility_is_public(app: DjangoTestApp):
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,size,string,,,,5,,,open,,,,,\n"
        ",,,,,,enum,,,'SMALL',,,,,,,,,\n"
        ",,,,,,,,,'BIG',,,,,,,,,\n"
        ",,,,,secret,string,,,,5,,private,open,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(metadata="datasets/gov/ivpk/adp"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = import_structure(structure, metadata_of(structure.dataset).first().metadata_version)

    ct = ContentType.objects.get_for_model(structure.dataset)
    representative = RepresentativeFactory(content_type=ct, object_id=structure.dataset.pk)
    app.set_user(representative.user)
    resp = app.get(reverse("dataset-structure-export-openapi", args=[structure.dataset.pk, version.pk]))

    assert resp.status_code == HTTPStatus.OK
    country = resp.json["components"]["schemas"]["Country"]
    assert {"id", "size"} <= set(country["properties"])
    assert "secret" not in country["properties"]
    assert country["properties"]["size"]["enum"][:2] == ["SMALL", "BIG"]
    assert "/datasets/gov/ivpk/adp/Country" in resp.json["paths"]


@pytest.mark.django_db
def test_imported_metadata_gets_develop_status(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
        ",,,,,administration,string,,,,5,,,open,dct:title,,,,\n"
        ",,,,,,enum,Size,,SMALL,,,,,,,,,\n"
        ",,,,,,,,,MEDIUM,,,,,,,,,\n"
        ",,,,,,,,,BIG,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(metadata="datasets/gov/ivpk/adp"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)

    resp_models = app.get(reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]))
    assert [model.status_codename for model in resp_models.context["models"]] == ["develop"]
    assert [prop.element.status for prop in resp_models.context["props"]] == [
        "develop",
        "develop",
        "develop",
    ]

    resp_props = app.get(reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "id"]))
    assert [model.status_codename for model in resp_props.context["models"]] == ["develop"]
    assert resp_props.context["prop"].element.status == "develop"

    resp_props = app.get(reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "title"]))
    assert [model.status_codename for model in resp_props.context["models"]] == ["develop"]
    assert resp_props.context["prop"].element.status == "develop"

    resp_props = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "administration"])
    )
    assert [model.status_codename for model in resp_props.context["models"]] == ["develop"]

    for enum_item in resp_props.context["enum_items"]:
        assert enum_item.element.status == "develop"


@pytest.mark.parametrize("status", [s for s in VersionStatus.values if s != VersionStatus.DRAFT])
@pytest.mark.django_db
def test_updating_metadata_in_not_draft_version_not_allowed(app: DjangoTestApp, status: str):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,discont,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
        ",,,,,administration,string,,,,5,,,open,dct:title,,,,\n"
        ",,,,,,enum,,,'''SMALL''',,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(metadata="datasets/gov/ivpk/adp"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)
    version.status = status
    version.draft = False
    version.save()
    enum_id = _first_enum_item_uuid(version)

    model_form = app.get(
        reverse("model-update", args=[structure.dataset.pk, version.pk, "Country"]), expect_errors=True
    )
    assert model_form.status_code == 302
    assert model_form.location == structure.dataset.get_absolute_url()

    property_form = app.get(
        reverse("property-update", args=[structure.dataset.pk, version.pk, "Country", "administration"]),
        expect_errors=True,
    )
    assert property_form.status_code == 302

    expected_location = reverse(
        "model-structure",
        args=[structure.dataset.pk, version.pk, "Country"],
    )
    assert property_form.location == expected_location

    enum_form = app.get(
        reverse("enum-update", args=[structure.dataset.pk, version.pk, "Country", "administration", enum_id]),
        expect_errors=True,
    )
    assert enum_form.status_code == 302

    expected_location = reverse(
        "property-structure", args=[structure.dataset.pk, version.pk, "Country", "administration"]
    )

    assert enum_form.location == expected_location


@pytest.mark.django_db
def test_draft_metadata_defaults_to_develop_after_hard_change(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,discont,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
        ",,,,,administration,string,,,,5,,,open,dct:title,,,,\n"
        ",,,,,,enum,,,'''SMALL''',,,,,,,,,\n"
        ",,,,,,,,,BIG,,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)

    enum_id = _first_enum_item_uuid(version)
    new_enum_name = "Largety"

    model_form = app.get(reverse("model-update", args=[structure.dataset.pk, version.pk, "Country"])).forms[
        "model-form"
    ]
    model_form["level"] = 3
    model_form.submit()

    property_form = app.get(
        reverse("property-update", args=[structure.dataset.pk, version.pk, "Country", "administration"])
    ).forms["property-form"]
    property_form["access"] = 2
    property_form.submit()

    enum_form = app.get(
        reverse("enum-update", args=[structure.dataset.pk, version.pk, "Country", "administration", enum_id])
    ).forms["enum-form"]
    enum_form["value"] = new_enum_name
    enum_form.submit()

    resp_models = app.get(reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]))
    assert [model.status_codename for model in resp_models.context["models"]] == ["develop"]

    resp_props = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "administration"])
    )
    assert resp_props.context["prop"].element.status == "develop"

    resp_props = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "administration"])
    )
    for enum_item in resp_props.context["enum_items"]:
        assert enum_item.element.status == "develop"


@pytest.mark.django_db
def test_changing_multiple_fields_in_draft_structure_respects_status(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,discont,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
        ",,,,,administration,string,,,,5,,,open,dct:title,,,,\n"
        ",,,,,,enum,,,'''SMALL''',,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)

    enum_id = _first_enum_item_uuid(version)
    new_enum_name = "Largety"

    model_form = app.get(reverse("model-update", args=[structure.dataset.pk, version.pk, "Country"])).forms[
        "model-form"
    ]
    model_form["level"] = 2
    model_form["status"] = 5
    model_form.submit()

    property_form = app.get(
        reverse("property-update", args=[structure.dataset.pk, version.pk, "Country", "administration"])
    ).forms["property-form"]
    property_form["access"] = 2
    property_form["status"] = 5
    property_form.submit()

    enum_form = app.get(
        reverse("enum-update", args=[structure.dataset.pk, version.pk, "Country", "administration", enum_id])
    ).forms["enum-form"]
    enum_form["value"] = new_enum_name
    enum_form["status"] = 5
    enum_form.submit()

    resp_models = app.get(reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]))
    assert [model.status_codename for model in resp_models.context["models"]] == ["deprecated"]

    resp_props = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "administration"])
    )
    assert resp_props.context["prop"].element.status == "deprecated"

    resp_props = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "administration"])
    )
    for enum_item in resp_props.context["enum_items"]:
        assert enum_item.element.status == "deprecated"


@pytest.mark.django_db
def test_draft_metadata_form_does_not_change_status_is_kept(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    app.set_user(user)
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
        ",,,,,,prefix,dct,,,,,,,http://purl.org/dc/terms/,,,,\n"
        ",datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        ",,,,Country,,,,,,,,,,,,,,\n"
        ",,,,,id,integer,,,,5,discont,,open,dct:identifier,,Identifikatorius,,\n"
        ",,,,,title,string,,,,5,,,private,dct:title,,,,\n"
        ",,,,,administration,string,,,,5,,,open,dct:title,,,,\n"
        ",,,,,,enum,,,'SMALL',,,,,,,,,\n"
        ",,,,,,,,,'''BIG''',,,,,,,,,\n"
        ",,,,,,,,,,,,,,,,,,\n"
    )
    dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure)

    enum_id = _first_enum_item_uuid(version)

    model_form = app.get(reverse("model-update", args=[structure.dataset.pk, version.pk, "Country"])).forms[
        "model-form"
    ]
    model_form.submit()

    property_form = app.get(
        reverse("property-update", args=[structure.dataset.pk, version.pk, "Country", "administration"])
    ).forms["property-form"]
    property_form.submit()

    enum_form = app.get(
        reverse("enum-update", args=[structure.dataset.pk, version.pk, "Country", "administration", enum_id])
    ).forms["enum-form"]
    enum_form.submit()

    resp_models = app.get(reverse("model-structure", args=[structure.dataset.pk, version.pk, "Country"]))
    assert [model.status_codename for model in resp_models.context["models"]] == ["develop"]

    resp_props = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "administration"])
    )
    assert resp_props.context["prop"].element.status == "develop"

    resp_props = app.get(
        reverse("property-structure", args=[structure.dataset.pk, version.pk, "Country", "administration"])
    )
    for enum_item in resp_props.context["enum_items"]:
        assert enum_item.element.status == "develop"


# Not all types tested. Only a few of them
@pytest.mark.django_db
@pytest.mark.parametrize("not_allowed_type", ["date", "geometry", "object"])
def test_property_enum_item_update__not_allowed_for_types_that_have_no_type_checker_class(
    app: DjangoTestApp, not_allowed_type: str
):
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = _enum_import(
        "enum-view-type",
        prop_cells={"type": not_allowed_type},
        items=(UPDATE_ITEM,),
        keep_metadata=True,
    )
    model, prop = _routed(version)
    item_uuid = _uuid_of(version, EnumItemElement, prepare="1")

    response = app.get(reverse("enum-update", args=[version.dataset.pk, version.pk, model.name, prop.name, item_uuid]))

    assert response.status_code == 302
    assert response.url == prop.get_absolute_url()


@pytest.mark.django_db
def test_props_metadata_rendering(app: DjangoTestApp) -> None:
    version = VersionFactory()
    add_model(version, "m-1", "test/dataset/TestModel")
    add_property(version, "p-1", "m-1", "prop_1", type="string", access="public", eli="https://example.com/prop_1")
    add_property(version, "p-2", "m-1", "prop_2", type="integer", access="public", eli="https://example.com/prop_2")

    response = app.get(_structure_model_page(version))

    assert response.status_code == 200
    assert 'href="https://example.com/prop_1"' in response.content.decode()
    assert 'href="https://example.com/prop_2"' in response.content.decode()


@pytest.mark.django_db
def test_property_update__ref_with_composite_key(app: DjangoTestApp):
    # Arrange
    user = UserFactory(is_staff=True)
    app.set_user(user)

    version = VersionFactory()
    dataset = version.dataset

    model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
    MetadataFactory(
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        name="test/dataset/TestModel",
        metadata_version=version,
    )
    add_model(version, model.element_uuid, "test/dataset/TestModel", uri="dcat:TestModel")

    # The model being referenced via ref
    ref_model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-2")
    MetadataFactory(
        uuid="m-2",
        content_type=ContentType.objects.get_for_model(ref_model),
        object_id=ref_model.pk,
        dataset=dataset,
        name="test/dataset/RefModel",
        metadata_version=version,
    )

    # Two properties on the ref model to use as composite key
    ref_property_1 = PropertyFactory(model=ref_model, metadata_version=version, element_uuid="p-1")
    MetadataFactory(
        uuid="p-1",
        content_type=ContentType.objects.get_for_model(ref_property_1),
        object_id=ref_property_1.pk,
        dataset=dataset,
        name="id",
        metadata_version=version,
    )
    ref_property_2 = PropertyFactory(model=ref_model, metadata_version=version, element_uuid="p-2")
    MetadataFactory(
        uuid="p-2",
        content_type=ContentType.objects.get_for_model(ref_property_2),
        object_id=ref_property_2.pk,
        dataset=dataset,
        name="name",
        metadata_version=version,
    )

    # Existing property that will be updated
    existing_prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-3")
    existing_metadata = MetadataFactory(
        uuid="p-3",
        content_type=ContentType.objects.get_for_model(existing_prop),
        object_id=existing_prop.pk,
        dataset=dataset,
        name="ref_field",
        type="string",
        metadata_version=version,
    )
    add_property(version, str(existing_metadata.uuid), model.element_uuid, "ref_field", type="string")

    # The reference model and its keys, as element rows (spec 6.2).
    add_model(version, "m-2", "test/dataset/RefModel")
    add_property(version, "p-1", "m-2", "id")
    add_property(version, "p-2", "m-2", "name")
    # Act
    form = app.get(reverse("property-update", args=[dataset.pk, version.pk, model.name, "ref_field"])).forms[
        "property-form"
    ]

    form["type"] = "ref"
    # Select2 fields load options dynamically via AJAX, so webtest cannot see
    # any options in the rendered HTML. force_value() bypasses option validation
    # and sets the value directly, skipping the "Option not found" error.
    form["ref"].force_value(ref_model.element_uuid)
    form["ref_props"].force_value([ref_property_1.element_uuid, ref_property_2.element_uuid])

    response = form.submit().follow()

    # Assert
    assert response.status_code == HTTPStatus.OK
    existing_prop.refresh_from_db()
    existing_metadata.refresh_from_db()
    # Check old PropertyList entries were cleared and new ones created
    property_list = PropertyList.objects.filter(
        content_type=ContentType.objects.get_for_model(Property),
        object_id=existing_prop.pk,
    ).order_by("order")

    assert property_list.count() == 2
    assert list(property_list.values_list("property", "order")) == [(ref_property_1.pk, 1), (ref_property_2.pk, 2)]


@pytest.mark.django_db
class TestModelDelete:
    def test_success(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        dataset = DatasetFactory()
        metadata_version = metadata_of(dataset).first().metadata_version
        model = ModelFactory(dataset=dataset, metadata_version=metadata_version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            dataset=dataset,
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            name=f"{dataset}/{model.pk}/TestModel",
            metadata_version=metadata_version,
        )

        mirror_legacy_structure(metadata_version)
        resp = app.post(reverse("model-delete", args=[dataset.pk, metadata_version.pk, "TestModel"]))
        assert resp.json == {"success": True}
        assert not Model.objects.filter(pk=model.pk).exists()

    def test_permission_denied(self, app: DjangoTestApp):
        user = UserFactory(is_staff=False)
        app.set_user(user)
        dataset = DatasetFactory()
        metadata_version = metadata_of(dataset).first().metadata_version
        model = ModelFactory(dataset=dataset, metadata_version=metadata_version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            dataset=dataset,
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            name=f"{dataset}/{model.pk}/TestModel",
            metadata_version=metadata_version,
        )

        mirror_legacy_structure(metadata_version)
        resp = app.post(
            reverse("model-delete", args=[dataset.pk, metadata_version.pk, "TestModel"]), expect_errors=True
        )
        assert resp.status_code == 403
        assert resp.json == {"error": "Permission denied"}
        assert Model.objects.filter(pk=model.pk).exists()

    @pytest.mark.parametrize("status", [s for s in VersionStatus.values if s != VersionStatus.DRAFT])
    def test_delete_on_not_draft_version(self, app: DjangoTestApp, status: str):
        user = UserFactory(is_staff=False)
        app.set_user(user)
        dataset = DatasetFactory()
        metadata_version = metadata_of(dataset).first().metadata_version
        metadata_version.status = status
        model = ModelFactory(dataset=dataset, metadata_version=metadata_version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            dataset=dataset,
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            name=f"{dataset}/{model.pk}/TestModel",
            metadata_version=metadata_version,
        )

        mirror_legacy_structure(metadata_version)
        resp = app.post(
            reverse("model-delete", args=[dataset.pk, metadata_version.pk, "TestModel"]), expect_errors=True
        )
        assert resp.status_code == 403
        assert resp.json == {"error": "Permission denied"}
        assert Model.objects.filter(pk=model.pk).exists()

    def test_not_found(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        dataset = DatasetFactory()
        metadata_version = metadata_of(dataset).first().metadata_version
        mirror_legacy_structure(metadata_version)
        resp = app.post(
            reverse("model-delete", args=[dataset.pk, metadata_version.pk, "NonExistent"]), expect_errors=True
        )
        assert resp.status_code == 404

    def test_requires_login(self, app: DjangoTestApp):
        dataset = DatasetFactory()
        metadata_version = metadata_of(dataset).first().metadata_version
        model = ModelFactory(dataset=dataset, metadata_version=metadata_version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            dataset=dataset,
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            name=f"{dataset}/{model.pk}/TestModel",
            metadata_version=metadata_version,
        )

        mirror_legacy_structure(metadata_version)
        resp = app.post(reverse("model-delete", args=[dataset.pk, metadata_version.pk, "TestModel"]))
        assert resp.status_code == 302  # redirect to login
        assert Model.objects.filter(pk=model.pk).exists()

    def test_delete_leaves_the_metadata_row_of_the_model(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        dataset = DatasetFactory()
        metadata_version = metadata_of(dataset).first().metadata_version
        model = ModelFactory(dataset=dataset, metadata_version=metadata_version, element_uuid="m-1")
        metadata = MetadataFactory(
            uuid="m-1",
            dataset=dataset,
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            name=f"{dataset}/{model.pk}/TestModel",
            metadata_version=metadata_version,
        )

        mirror_legacy_structure(metadata_version)
        app.post(reverse("model-delete", args=[dataset.pk, metadata_version.pk, "TestModel"]))

        assert not Model.objects.filter(pk=model.pk).exists()
        # No `GenericRelation` (spec 6.9, D-080): the delete no longer removes the row, and nothing reads it.
        assert Metadata.objects.filter(pk=metadata.pk).exists()

    def test_get_method_not_allowed(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        dataset = DatasetFactory()
        metadata_version = metadata_of(dataset).first().metadata_version
        model = ModelFactory(dataset=dataset, metadata_version=metadata_version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            dataset=dataset,
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            name=f"{dataset}/{model.pk}/TestModel",
            metadata_version=metadata_version,
        )

        mirror_legacy_structure(metadata_version)
        resp = app.get(reverse("model-delete", args=[dataset.pk, metadata_version.pk, "TestModel"]), expect_errors=True)
        assert resp.status_code == 405


class TestStructure(BaseTestCreateManifest):
    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_import_and_export_does_not_strip_ref_property_source_prefixes(self, app: DjangoTestApp):
        """The problem is that type `ref` property.ref removed prefixes `/`, they should not be removed.

        Incorrect: `/datasets/gov/ref/dataset/Continent` -> `datasets/gov/ref/dataset/Continent`
        Correct:   `/datasets/gov/ref/dataset/Continent` -> `/datasets/gov/ref/dataset/Continent`
        """
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,,\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\n"
            '3,,,,Country,,,"id,title",,,,,,,,,,,\n'
            "4,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "5,,,,,continent,ref,/datasets/gov/ref/dataset/Continent,,,5,,,open,dct:continent,,,,\n"
        )
        dataset = self._create_manifest(manifest, "Dataset", "Dataset with ref property")

        response = app.get(reverse("dataset-structure-export", args=[dataset.pk, dataset.latest_version().pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description",
            "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,,,Dataset,Dataset with ref property",
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,",
            "3,,,,Country,,,id,,,,,,,develop,,,,,,",
            "4,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,",
            "5,,,,,continent,ref,/datasets/gov/ref/dataset/Continent,,,,,,5,develop,,open,dct:continent,,,",
            ",,,,,,,,,,,,,,,,,,,,",
        ]

    @pytest.mark.xfail(strict=True, reason="Spinta rejects the input, export answers 409 (task 54, section 4)")
    def test_export__resource_and_param_rows_exported_with_all_columns(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/test,,,,,,,,,,,,,,,,,,,\n"
            "2,,resource_wsdl,,,,wsdl,,http://127.0.0.1:8001/api/v1/test/testing/?wsdl,,,,,,,,,,,,\n"
            "3,,resource_soap,,,,soap,,TestTesting.TestPort.TestPort.test,,wsdl(rc_wsdl),,,,,,,,,,\n"
            "4,,,,,,param,action_type,input/ActionType,,input(),,,,,,,,,,\n"
            "5,,,,Soap,,,,/,,,,,,,,open,,,,\n"
            "6,,,,,response_data,string,,ResponseData,,base64(),,,,,,,,,,\n"
            "7,,,,,action_type,string required,,,,param(action_type),,,,,,,,,,\n"
            ",,,,,,,,,,,,,,,,,,,,\n"
            "8,,resource_xml,,,,dask/xml,,,,eval(param(nested_xml)),,,,,,,\n"
            "9,,,,,,param,nested_xml,Soap,,read().response_data,,,,,,,\n"
            "10,,,,Approver,,,,,,,,,0,,,,,,Approver,\n"
            "11,,,,,company_name,string,,ApproverCompanyName/text(),,,,,4,,,,,,,\n"
        )
        dataset = self._create_manifest(manifest, "Title", "Description")

        response = app.get(reverse("dataset-structure-export", args=[dataset.pk, dataset.latest_version().pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description",
            "1,datasets/gov/ivpk/test,,,,,,,,,,,,,,,,,,Title,Description",
            "2,,resource_wsdl,,,,wsdl,,http://127.0.0.1:8001/api/v1/test/testing/?wsdl,,,,,,,,,,,resource_wsdl,",
            "3,,resource_soap,,,,soap,,TestTesting.TestPort.TestPort.test,,wsdl(rc_wsdl),,,,,,,,,resource_soap,",
            "4,,,,,,param,action_type,input/ActionType,,input(),,,,develop,,,,,,",
            "5,,,,Soap,,,,/,,,,,,develop,,open,,,,",
            "6,,,,,response_data,string,,ResponseData,,base64(),,,,develop,,,,,,",
            "7,,,,,action_type,string required,,,,param(action_type),,,,develop,,,,,,",
            ",,,,,,,,,,,,,,,,,,,,",
            ",,/,,,,,,,,,,,,,,,,,,",
            "8,,resource_xml,,,,dask/xml,,,,eval(param(nested_xml)),,,,,,,,,resource_xml,",
            "9,,,,,,param,nested_xml,Soap,,read().response_data,,,,develop,,,,,,",
            "10,,,,Approver,,,,,,,,,0,develop,,,,,Approver,",
            "11,,,,,company_name,string,,ApproverCompanyName/text(),,,,,4,develop,,,,,,",
            ",,,,,,,,,,,,,,,,,,,,",
        ]

    @pytest.mark.xfail(strict=True, reason="Spinta rejects the input, export answers 409 (task 54, section 4)")
    def test_export__repeat_import_correctly_updates_manifest_rows(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest_no_prepare = (
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/test,,,,,,,,,,,,,,,,,,,\n"
            "2,,service,,,,dask/xml,,,,,,,,,,,,,\n"
        )
        dataset = self._create_manifest(manifest_no_prepare, "Title", "Description")
        version = dataset.latest_version()

        manifest_with_prepare = (
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/test,,,,,,,,,,,,,,,,,,,\n"
            "2,,service,,,,dask/xml,,,,eval(param(nested_xml)),,,,,,,,\n"
        )

        # Second import to test updates
        structure = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest_with_prepare)), dataset=dataset
        )
        dataset.current_structure = structure
        dataset.save()
        import_structure(structure, metadata_version=version)

        response = app.get(reverse("dataset-structure-export", args=[dataset.pk, version.pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description",
            "1,datasets/gov/ivpk/test,,,,,,,,,,,,,,,,,,Title,Description",
            "2,,service,,,,dask/xml,,,,eval(param(nested_xml)),,,,,,,,,service,",
        ]

    @pytest.mark.xfail(strict=True, reason="Spinta rejects the input, export answers 409 (task 54, section 4)")
    def test_export__duplicated_source_exports_resources_correctly(self, app: DjangoTestApp):
        """Ensure that resources that have an identical source column value are exported correctly."""
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/test,,,,,dataset,,,,,,,,,,,\n"
            "2,,nested_read,,,,dask/xml,,,eval(param(nested_xml)),,,,,,,,\n"
            "3,,,,,,param,nested_xml,GetData,read().response_data,,,,,,,,\n"
            "4,,,,,,param,action_type,input/ActionType,input(),,,,,,,,\n"
            "5,,,,Country,,,,countries/countryData,,,,,open,,,,\n"
            "6,,,,,id,string,,id,,,,,,,,,\n"
            ",,,,,,,,,,,,,,,,,\n"
            "7,,nested_read_multiple,,,,dask/xml,,,eval(param(nested_xml)),,,,,,,,\n"
            "8,,,,,,param,nested_xml,GetDataMultiple,read().response_data,,,,,,,,\n"
            "9,,,,CountryMultiple,,,,countries/countryData,,,,,public,,,,\n"
            "10,,,,,id,string,,id,,,,,,,,,\n"
            ",,,,,,,,,,,,,,,,,\n"
        )
        dataset = self._create_manifest(manifest, "Dataset", "Dataset with ref property")

        response = app.get(reverse("dataset-structure-export", args=[dataset.pk, dataset.latest_version().pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description",
            "1,datasets/gov/ivpk/test,,,,,,,,,,,,,,,,,,Dataset,Dataset with ref property",
            "2,,nested_read,,,,dask/xml,,,,eval(param(nested_xml)),,,,,,,,,nested_read,",
            "3,,,,,,param,nested_xml,GetData,,read().response_data,,,,develop,,,,,,",
            "4,,,,,,param,action_type,input/ActionType,,input(),,,,develop,,,,,,",
            "5,,,,Country,,,,countries/countryData,,,,,,develop,,open,,,,",
            "6,,,,,id,string,,id,,,,,,develop,,,,,,",
            ",,,,,,,,,,,,,,,,,,,,",
            ",,/,,,,,,,,,,,,,,,,,,",
            "7,,nested_read_multiple,,,,dask/xml,,,,eval(param(nested_xml)),,,,,,,,,nested_read_multiple,",
            "8,,,,,,param,nested_xml,GetDataMultiple,,read().response_data,,,,develop,,,,,,",
            "9,,,,CountryMultiple,,,,countries/countryData,,,,,,develop,,public,,,,",
            "10,,,,,id,string,,id,,,,,,develop,,,,,,",
            ",,,,,,,,,,,,,,,,,,,,",
        ]

    @pytest.mark.xfail(strict=True, reason="Spinta writer drops level 0 (absent) of a model (task 54, section 5)")
    def test_export__model_and_reference_as_base_in_file(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/example,,,,,,,,,,,,,,,,\n"
            "2,,,,Animal,,,,,,0,completed,public,,,,,\n"
            "3,,,,,id,string,,source_animal_id,,4,completed,package,protected,,,,\n"
            "4,,,Animal,,,,,,,1,completed,public,,,,,\n"
            "5,,,,Dog,,,,,,0,completed,public,,,,,\n"
            "6,,,,,action,string,,source_dog_action,,4,completed,package,protected,,,,\n"
            ",,,/,,,,,,,,,,,,,,\n"
        )

        dataset = self._create_manifest(manifest, "Dataset", "Dataset with ref property")

        response = app.get(reverse("dataset-structure-export", args=[dataset.pk, dataset.latest_version().pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r",
            "1,datasets/gov/ivpk/example,,,,,,,,,,,,,,,,,,Dataset,Dataset with ref property\r",
            ",,,,,,,,,,,,,,,,,,,,\r",
            "2,,,,Animal,,,,,,,,,0,completed,public,,,,,\r",
            "3,,,,,id,string,,source_animal_id,,,,,4,completed,package,protected,,,,\r",
            ",,,,,,,,,,,,,,,,,,,,\r",
            "4,,,Animal,,,,,,,,,,,,,,,,,\r",
            "5,,,,Dog,,,,,,,,,0,completed,public,,,,,\r",
            "6,,,,,action,string,,source_dog_action,,,,,4,completed,package,protected,,,,\r",
            "",
        ]

    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_export__model_and_reference_as_base_in_two_different_files(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        model_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/example,,,,,,,,,,,,,,,,\n"
            "2,,,,Animal,,,,,,0,completed,public,,,,,\n"
            "3,,,,,id,string,,source_animal_id,,4,completed,package,protected,,,,\n"
        )
        model_dataset = self._create_manifest(model_manifest, "Model Dataset", "Dataset that defines base model.")
        model_version = model_dataset.latest_version()
        model_version.status = VersionStatus.STABLE
        model_version.save()

        base_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/test/example2,,,,,,,,,,,,,,,,\n"
            "2,,,datasets/gov/ivpk/example/Animal,,,,,,,1,completed,public,,,,,\n"
            "3,,,,Dog,,,,,,0,completed,public,,,,,\n"
            "4,,,,,action,string,,source_dog_action,,4,completed,package,protected,,,,\n"
            ",,,/,,,,,,,,,,,,,,\n"
        )
        dataset = self._create_manifest(
            base_manifest,
            "Base Dataset",
            "Dataset that references model with base",
            whitelisted_names=["datasets/gov/test/"],
        )

        response = app.get(reverse("dataset-structure-export", args=[dataset.pk, dataset.latest_version().pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description",
            "1,datasets/gov/ivpk/example,,,,,,,,,,,,,,,,,,Model Dataset,Dataset that defines base model.",
            "2,,,,Animal,,,,,,,,,0,completed,public,,,,,",
            "1,datasets/gov/test/example2,,,,,,,,,,,,,,,,,,Base Dataset,Dataset that references model with base",
            "2,,,datasets/gov/ivpk/example/Animal,,,,,,,,,,,,,,,,,",
            "3,,,,Dog,,,,,,,,,0,completed,public,,,,,",
            "4,,,,,action,string,,source_dog_action,,,,,4,completed,package,protected,,,,",
            ",,,,,,,,,,,,,,,,,,,,",
        ]

    def test_export__model_and_reference_different_files_model_is_not_released(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        model_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/example,,,,,,,,,,,,,,,,\n"
            "2,,,,Animal,,,,,,0,completed,public,,,,,\n"
            "3,,,,,id,string,,source_animal_id,,4,completed,package,protected,,,,\n"
        )
        self._create_manifest(model_manifest, "Model Dataset", "Dataset that defines base model.")

        base_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/test/example2,,,,,,,,,,,,,,,,\n"
            "2,,,datasets/gov/ivpk/example/Animal,,,,,,,1,completed,public,,,,,\n"
            "3,,,,Dog,,,,,,0,completed,public,,,,,\n"
            "4,,,,,action,string,,source_dog_action,,4,completed,package,protected,,,,\n"
            ",,,/,,,,,,,,,,,,,,\n"
        )
        dataset = self._create_manifest(
            base_manifest,
            "Base Dataset",
            "Dataset that references model with base",
            whitelisted_names=["datasets/gov/test/"],
        )

        response = app.get(reverse("dataset-structure-export", args=[dataset.pk, dataset.latest_version().pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description",
            "1,datasets/gov/test/example2,,,,,,,,,,,,,,,,,,Base Dataset,Dataset that references model with base",
            ",,,,,,,,,,,,,,,,,,,,",
            "3,,,,Dog,,,,,,,,,0,completed,public,,,,,",
            "4,,,,,action,string,,source_dog_action,,,,,4,completed,package,protected,,,,",
        ]

        error_comment = Comment.objects.get(content_type=ContentType.objects.get_for_model(Model))
        assert error_comment.type == Comment.STRUCTURE_ERROR
        assert error_comment.body == (
            "Nepavyko susieti bazinio modelio „datasets/gov/ivpk/example/Animal“. "
            "Įsitikinkite, kad jis egzistuoja ir turi patvirtintą (stabilią) versiją."
        )

    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_export__base_reference_without_defined_model(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/example,,,,,,,,,,,,,,,,\n"
            "2,,,Animal,,,,,,,1,completed,public,,,,,\n"
            "3,,,,Dog,,,,,,0,completed,public,,,,,\n"
            "4,,,,,action,string,,source_dog_action,,4,completed,package,protected,,,,\n"
            ",,,/,,,,,,,,,,,,,,\n"
        )

        dataset = self._create_manifest(manifest, "Dataset", "Dataset with ref property")

        response = app.get(reverse("dataset-structure-export", args=[dataset.pk, dataset.latest_version().pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [  # Base could not be linked, so it is missing.
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description",
            "1,datasets/gov/ivpk/example,,,,,,,,,,,,,,,,,,Dataset,Dataset with ref property",
            "3,,,,Dog,,,,,,,,,0,completed,public,,,,,",
            "4,,,,,action,string,,source_dog_action,,,,,4,completed,package,protected,,,,",
            ",,,,,,,,,,,,,,,,,,,,",
        ]

        error_comment = Comment.objects.get(content_type=ContentType.objects.get_for_model(Model))
        assert error_comment.type == Comment.STRUCTURE_ERROR
        assert error_comment.body == (
            "Nepavyko susieti bazinio modelio „datasets/gov/ivpk/example/Animal“. "
            "Įsitikinkite, kad jis egzistuoja ir turi patvirtintą (stabilią) versiją."
        )

    @pytest.mark.xfail(strict=True, reason="Spinta writer drops golden blank rows (task 54, section 2)")
    def test_export__comments_exported_correctly(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/test,,,,,,,,,,,,,,,,\n"
            "2,,,,Animal,,,,source_animal_model,,,,,,,,,\n"
            '3,,,,,,comment,model,,"update(model: ""Animal/:part"")",2,completed,protected,open,https://github.com/example/issues/1,,,\n'
            "4,,,,,id,string,,source_animal_id,,4,,,,,,,\n"
            "5,,,Animal,,,,,,,,,,,,,,\n"
            '6,,,,,,comment,model,,"update(model: ""Animal"")",2,completed,protected,open,https://github.com/example/issues/2,,,\n'
            "7,,,,Dog,,,,,,,,,,,,,\n"
            "8,,,,,action,string,,source_dog_action,,4,,,,,,,\n"
        )
        dataset = self._create_manifest(manifest, "Dataset", "Dataset with ref property")

        response = app.get(reverse("dataset-structure-export", args=[dataset.pk, dataset.latest_version().pk]))
        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description",
            "1,datasets/gov/ivpk/test,,,,,,,,,,,,,,,,,,Dataset,Dataset with ref property",
            "2,,,,Animal,,,,source_animal_model,,,,,,develop,,,,,,",
            '3,,,,,,comment,model,,,"update(model: ""Animal/:part"")",,,2,develop,,open,https://github.com/example/issues/1,,,',
            "4,,,,,id,string,,source_animal_id,,,,,4,develop,,,,,,",
            ",,,,,,,,,,,,,,,,,,,,",
            "5,,,Animal,,,,,,,,,,,,,,,,,",
            '6,,,,,,comment,model,,,"update(model: ""Animal"")",,,2,develop,,open,https://github.com/example/issues/2,,,',
            "7,,,,Dog,,,,,,,,,,develop,,,,,,",
            "8,,,,,action,string,,source_dog_action,,,,,4,develop,,,,,,",
            ",,,,,,,,,,,,,,,,,,,,",
        ]

    @pytest.mark.xfail(
        strict=True, reason="Spinta writer writes the enum name into ref of a property enum (task 54, section 5)"
    )
    def test_export__boolean_enums(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,\n"
            "2,,,,Approver,,,,,,1,,,,,,,\n"
            "3,,,,,is_active,boolean,,IsActive/text(),,,,,4,,,,,,,\n"
            "4,,,,,,enum,,True,true,,,,,,,,,,,\n"
            "5,,,,,,,,False,false,,,,,,,,,,,\n"
        )
        dataset = self._create_manifest(manifest, "Dataset", "Dataset")

        response = app.get(reverse("dataset-structure-export-no-version", args=[dataset.pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r",
            "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,,,Dataset,Dataset\r",
            ",,,,,,,,,,,,,,,,,,,,\r",
            "2,,,,Approver,,,,,,,,,1,develop,,,,,,\r",
            "3,,,,,is_active,boolean,,IsActive/text(),,,,,,develop,,,,,,\r",
            "4,,,,,,enum,,True,,true,,,,develop,,,,,,\r",
            "5,,,,,,,,False,,false,,,,develop,,,,,,\r",
            "",
        ]

    @pytest.mark.xfail(
        strict=True, reason="Spinta writer writes the enum name into ref of a property enum (task 54, section 5)"
    )
    def test_export__number_enums(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/example,,,,,,,,,,,,,,,,\n"
            "2,,,,Dataset,,,,,,1,,,,,,,\n"
            "3,,,,,type,number required,,TypeID/text(),,,,,4,,,,,,,\n"
            "4,,,,,,enum,,1.1,1.2,,,,,,,,,,,\n"
            "5,,,,,,,,1.3,1.4,,,,,,,,,,,\n"
        )
        dataset = self._create_manifest(manifest, "Dataset", "Dataset")

        response = app.get(reverse("dataset-structure-export-no-version", args=[dataset.pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r",
            "1,datasets/gov/ivpk/example,,,,,,,,,,,,,,,,,,Dataset,Dataset\r",
            ",,,,,,,,,,,,,,,,,,,,\r",
            "2,,,,Dataset,,,,,,,,,1,develop,,,,,,\r",
            "3,,,,,type,number required,,TypeID/text(),,,,,,develop,,,,,,\r",
            "4,,,,,,enum,,1.1,,1.2,,,,develop,,,,,,\r",
            "5,,,,,,,,1.3,,1.4,,,,develop,,,,,,\r",
            "",
        ]

    @pytest.mark.django_db
    def test_export__property_level_enum_ref_is_empty(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,\n"
            "2,,,,,,enum,DatasetEnum,,1,,,,,,,,\n"
            "3,,,,,,,,,2,,,,,,,,\n"
            "4,,,,Dataset,,,,,,1,,,,,,,\n"
            "5,,,,,code,integer,,,,4,,,,,,,\n"
            "6,,,,,,enum,,,10,,,,,,,,\n"
            "7,,,,,,,,,20,,,,,,,,\n"
        )
        dataset = self._create_manifest(manifest, "Dataset", "Dataset")

        response = app.get(reverse("dataset-structure-export-no-version", args=[dataset.pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description",
            "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,,,Dataset,Dataset",
            "2,,,,,,enum,DatasetEnum,,,1,,,,develop,,,,,,",
            "3,,,,,,,,,,2,,,,develop,,,,,,",
            ",,,,,,,,,,,,,,,,,,,,",
            "4,,,,Dataset,,,,,,,,,1,develop,,,,,,",
            "5,,,,,code,integer,,,,,,,4,develop,,,,,,",
            "6,,,,,,enum,,,,10,,,,develop,,,,,,",
            "7,,,,,,,,,,20,,,,develop,,,,,,",
        ]

    @pytest.mark.django_db
    def test_export__property_level_enum_with_ref_on_import_exports_empty_ref(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,\n"
            "2,,,,Dataset,,,,,,1,,,,,,,\n"
            "3,,,,,code,integer,,,,4,,,,,,,\n"
            "4,,,,,,enum,SomeName,,10,,,,,,,,\n"
            "5,,,,,,,,,20,,,,,,,,\n"
        )
        dataset = self._create_manifest(manifest, "Dataset", "Dataset")

        response = app.get(reverse("dataset-structure-export-no-version", args=[dataset.pk]))

        assert response.status_code == HTTPStatus.OK
        assert response.text.splitlines() == [
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description",
            "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,,,Dataset,Dataset",
            ",,,,,,,,,,,,,,,,,,,,",
            "2,,,,Dataset,,,,,,,,,1,develop,,,,,,",
            "3,,,,,code,integer,,,,,,,4,develop,,,,,,",
            "4,,,,,,enum,,,,10,,,,develop,,,,,,",
            "5,,,,,,,,,,20,,,,develop,,,,,,",
        ]


class TestStructureExportDependentModels(BaseTestCreateManifest):
    @pytest.mark.django_db
    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_structure_export_dependent_models(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        ref_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "7,datasets/gov/ref/dataset,,,,,,,,,,,,,,,,,\n"
            "8,,,,Continent,,,id,,,,,,,,,,,\n"
            "9,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "10,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
        )
        ref_dataset = self._create_manifest(
            ref_manifest,
            "Referenced Dataset",
            "Dataset that will be referenced",
            whitelisted_names=["datasets/gov/ref/"],
        )

        main_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\n"
            '3,,,,Country,,,"id,title",,,,,,,,,,,\n'
            "4,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "5,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
            "6,,,,,continent,ref,/datasets/gov/ref/dataset/Continent,,,5,,,open,dct:continent,,,,\n"
        )
        main_dataset = self._create_manifest(
            main_manifest,
            "Main Dataset",
            "Dataset with reference to other dataset",
            whitelisted_names=["datasets/gov/main/"],
        )

        country_model = _legacy_model_named(main_dataset.latest_version(), "datasets/gov/main/dataset/Country")
        continent_model = _legacy_model_named(ref_dataset.latest_version(), "datasets/gov/ref/dataset/Continent")
        assert country_model is not None
        assert continent_model is not None

        assert Property.objects.filter(
            model=country_model,
            ref_model=continent_model,
        ).exists()

        resp = app.get(reverse("dataset-structure-export", args=[main_dataset.pk, main_dataset.latest_version().pk]))
        assert resp.text == (
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
            "7,datasets/gov/ref/dataset,,,,,,,,,,,,,,,,,,Referenced Dataset,Dataset that will be referenced\r\n"
            "8,,,,Continent,,,id,,,,,,,develop,,,,,,\r\n"
            "9,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,,Main Dataset,Dataset with reference to other dataset\r\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\r\n"
            '3,,,,Country,,,"id, title",,,,,,,develop,,,,,,\r\n'
            "4,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            "5,,,,,title,string,,,,,,,5,develop,,open,dct:title,,,\r\n"
            "6,,,,,continent,ref,/datasets/gov/ref/dataset/Continent,,,,,,5,develop,,open,dct:continent,,,\r\n"
            ",,,,,,,,,,,,,,,,,,,,\r\n"
        )

    @pytest.mark.django_db
    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_structure_export_dependent_models_multiple_pk(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        ref_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "7,datasets/gov/ref/dataset,,,,,,,,,,,,,,,,,\n"
            '8,,,,Continent,,,"id, title",,,,,,,,,,,\n'
            "9,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "10,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
            "11,,,,,other,string,,,,5,,,open,dct:other,,,,\n"
        )
        self._create_manifest(
            ref_manifest,
            "Referenced Dataset",
            "Dataset that will be referenced",
            whitelisted_names=["datasets/gov/ref/"],
        )

        main_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\n"
            '3,,,,Country,,,"id,title",,,,,,,,,,,\n'
            "4,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "5,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
            "6,,,,,continent,ref,/datasets/gov/ref/dataset/Continent,,,5,,,open,dct:continent,,,,\n"
        )
        main_dataset = self._create_manifest(
            main_manifest,
            "Main Dataset",
            "Dataset with reference to other dataset",
            whitelisted_names=["datasets/gov/main/"],
        )

        resp = app.get(reverse("dataset-structure-export", args=[main_dataset.pk, main_dataset.latest_version().pk]))
        assert resp.text == (
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
            "7,datasets/gov/ref/dataset,,,,,,,,,,,,,,,,,,Referenced Dataset,Dataset that will be referenced\r\n"
            '8,,,,Continent,,,"id, title",,,,,,,develop,,,,,,\r\n'
            "9,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            "10,,,,,title,string,,,,,,,5,develop,,open,dct:title,,,\r\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,,Main Dataset,Dataset with reference to other dataset\r\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\r\n"
            '3,,,,Country,,,"id, title",,,,,,,develop,,,,,,\r\n'
            "4,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            "5,,,,,title,string,,,,,,,5,develop,,open,dct:title,,,\r\n"
            "6,,,,,continent,ref,/datasets/gov/ref/dataset/Continent,,,,,,5,develop,,open,dct:continent,,,\r\n"
            ",,,,,,,,,,,,,,,,,,,,\r\n"
        )

    @pytest.mark.django_db
    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_structure_export_dependent_models__depth_2(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        other_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "12,datasets/gov/other/dataset,,,,,,,,,,,,,,,,,\n"
            "13,,,,Other,,,title,,,,,,,,,,,\n"
            "14,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
            "15,,,,,other,string,,,,5,,,open,dct:other,,,,\n"
        )
        self._create_manifest(
            other_manifest, "Other Dataset", "Dependent dataset depth 2", whitelisted_names=["datasets/gov/other/"]
        )
        ref_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "7,datasets/gov/ref/dataset,,,,,,,,,,,,,,,,,\n"
            '8,,,,Continent,,,"id, title",,,,,,,,,,,\n'
            "9,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "10,,,,,title,ref,/datasets/gov/other/dataset/Other,,,5,,,open,dct:title,,,,\n"
            "11,,,,,other,string,,,,5,,,open,dct:other,,,,\n"
        )
        self._create_manifest(
            ref_manifest, "Referenced Dataset", "Dependent dataset depth 1", whitelisted_names=["datasets/gov/ref/"]
        )

        main_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\n"
            '3,,,,Country,,,"id,title",,,,,,,,,,,\n'
            "4,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "5,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
            "6,,,,,continent,ref,/datasets/gov/ref/dataset/Continent,,,5,,,open,dct:continent,,,,\n"
        )
        main_dataset = self._create_manifest(
            main_manifest, "Main Dataset", "Root dataset", whitelisted_names=["datasets/gov/main/"]
        )

        resp = app.get(reverse("dataset-structure-export", args=[main_dataset.pk, main_dataset.latest_version().pk]))
        assert resp.text == (
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
            "12,datasets/gov/other/dataset,,,,,,,,,,,,,,,,,,Other Dataset,Dependent dataset depth 2\r\n"
            "13,,,,Other,,,title,,,,,,,develop,,,,,,\r\n"
            "14,,,,,title,string,,,,,,,5,develop,,open,dct:title,,,\r\n"
            "7,datasets/gov/ref/dataset,,,,,,,,,,,,,,,,,,Referenced Dataset,Dependent dataset depth 1\r\n"
            '8,,,,Continent,,,"id, title",,,,,,,develop,,,,,,\r\n'
            "9,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            "10,,,,,title,ref,/datasets/gov/other/dataset/Other,,,,,,5,develop,,open,dct:title,,,\r\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,,Main Dataset,Root dataset\r\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\r\n"
            '3,,,,Country,,,"id, title",,,,,,,develop,,,,,,\r\n'
            "4,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            "5,,,,,title,string,,,,,,,5,develop,,open,dct:title,,,\r\n"
            "6,,,,,continent,ref,/datasets/gov/ref/dataset/Continent,,,,,,5,develop,,open,dct:continent,,,\r\n"
            ",,,,,,,,,,,,,,,,,,,,\r\n"
        )

    @pytest.mark.django_db
    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_structure_export_dependent_models__ref_non_existent(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        main_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\n"
            '3,,,,Country,,,"id,title",,,,,,,,,,,\n'
            "4,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "5,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
            "6,,,,,continent,ref,/datasets/gov/ref/dataset/Continent,,,5,,,open,dct:continent,,,,\n"
        )
        main_dataset = self._create_manifest(
            main_manifest,
            "Main Dataset",
            "Dataset with reference to other dataset",
            whitelisted_names=["datasets/gov/main/"],
        )

        resp = app.get(reverse("dataset-structure-export", args=[main_dataset.pk, main_dataset.latest_version().pk]))
        assert resp.text == (
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,,Main Dataset,Dataset with reference to other dataset\r\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\r\n"
            '3,,,,Country,,,"id, title",,,,,,,develop,,,,,,\r\n'
            "4,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            "5,,,,,title,string,,,,,,,5,develop,,open,dct:title,,,\r\n"
            "6,,,,,continent,ref,/datasets/gov/ref/dataset/Continent,,,,,,5,develop,,open,dct:continent,,,\r\n"
            ",,,,,,,,,,,,,,,,,,,,\r\n"
        )

    @pytest.mark.django_db
    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_structure_export_dependent_models__with_base(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        ref_depth_1_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "7,datasets/gov/ref/d1,,,,,,,,,,,,,,,,,\n"
            "8,,,,D1BaseModel,,,id,,,,,,,,,,,\n"
            "9,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "10,,,,,prop1,string,,,,5,,,open,dct:prop1,,,,\n"
            "11,,,D1BaseModel,,,,,,,,,,,,,,\n"
            "12,,,,D1Model1,,,id,,,,,,,,,,,\n"
            "13,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "14,,,,,prop1,string,,,,5,,,open,dct:prop1,,,,\n"
            '15,,,,D1Model2,,,"id, prop2",,,,,,,,,,,\n'
            "16,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "17,,,,,prop2,string,,,,5,,,open,dct:prop2,,,,\n"
        )
        self._create_manifest(
            ref_depth_1_manifest,
            "Referenced Dataset",
            "Dataset with reference to other dataset",
            whitelisted_names=["datasets/gov/ref/"],
        )
        main_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\n"
            '3,,,,MainModel,,,"id,prop1",,,,,,,,,,,\n'
            "4,,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,,\n"
            "5,,,,,prop1,string,,,,5,,,open,dct:prop1,,,,\n"
            "6,,,,,prop2,ref,/datasets/gov/ref/d1/D1Model1,,,5,,,open,dct:prop2,,,,\n"
            "7,,,,,prop3,ref,/datasets/gov/ref/d1/D1Model2,,,5,,,open,dct:prop3,,,,\n"
        )
        main_dataset = self._create_manifest(
            main_manifest,
            "Main Dataset",
            "Dataset with reference to other dataset",
            whitelisted_names=["datasets/gov/main/"],
        )
        resp = app.get(reverse("dataset-structure-export", args=[main_dataset.pk, main_dataset.latest_version().pk]))
        assert resp.text == (
            "id,dataset,resource,base,model,property,type,ref,source,source.type,prepare,origin,count,level,status,visibility,access,uri,eli,title,description\r\n"
            "7,datasets/gov/ref/d1,,,,,,,,,,,,,,,,,,Referenced Dataset,Dataset with reference to other dataset\r\n"
            "8,,,,D1BaseModel,,,id,,,,,,,develop,,,,,,\r\n"
            "9,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            "11,,,D1BaseModel,,,,,,,,,,,,,,,,,\r\n"
            "12,,,,D1Model1,,,id,,,,,,,develop,,,,,,\r\n"
            "13,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            '15,,,,D1Model2,,,"id, prop2",,,,,,,develop,,,,,,\r\n'
            "16,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            "17,,,,,prop2,string,,,,,,,5,develop,,open,dct:prop2,,,\r\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,,Main Dataset,Dataset with reference to other dataset\r\n"
            "2,,dataset,,,,,,https://get.data.gov.lt/datasets/gov/main/dataset/:ns,,,,,,,,,,,dataset,\r\n"
            '3,,,,MainModel,,,"id, prop1",,,,,,,develop,,,,,,\r\n'
            "4,,,,,id,integer,,,,,,,5,develop,,open,dct:identifier,,Identifikatorius,\r\n"
            "5,,,,,prop1,string,,,,,,,5,develop,,open,dct:prop1,,,\r\n"
            "6,,,,,prop2,ref,/datasets/gov/ref/d1/D1Model1,,,,,,5,develop,,open,dct:prop2,,,\r\n"
            "7,,,,,prop3,ref,/datasets/gov/ref/d1/D1Model2,,,,,,5,develop,,open,dct:prop3,,,\r\n"
            ",,,,,,,,,,,,,,,,,,,,\r\n"
        )

    @pytest.mark.django_db
    def test_structure_export_dependent_models__non_pk_ref_not_followed(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        orphan_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "20,datasets/gov/orphan/dataset,,,,,,,,,,,,,,,,,\n"
            "21,,,,Orphan,,,id,,,,,,,,,,,\n"
            "22,,,,,id,integer,,,,5,,,open,,,,,\n"
        )
        self._create_manifest(
            orphan_manifest, "Orphan Dataset", "Should not be included", whitelisted_names=["datasets/gov/orphan/"]
        )

        ref_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "10,datasets/gov/ref/dataset,,,,,,,,,,,,,,,,,\n"
            "11,,,,RefModel,,,id,,,,,,,,,,,\n"
            "12,,,,,id,integer,,,,5,,,open,,,,,\n"
            "13,,,,,non_pk_ref,ref,/datasets/gov/orphan/dataset/Orphan,,,5,,,open,,,,,\n"
        )
        self._create_manifest(ref_manifest, "Ref Dataset", "Has non-PK ref", whitelisted_names=["datasets/gov/ref/"])

        main_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,\n"
            "2,,,,Main,,,id,,,,,,,,,,,\n"
            "3,,,,,id,integer,,,,5,,,open,,,,,\n"
            "4,,,,,ref_prop,ref,/datasets/gov/ref/dataset/RefModel,,,5,,,open,,,,,\n"
        )
        main_dataset = self._create_manifest(
            main_manifest, "Main Dataset", "Root", whitelisted_names=["datasets/gov/main/"]
        )

        resp = app.get(reverse("dataset-structure-export", args=[main_dataset.pk, main_dataset.latest_version().pk]))

        assert "datasets/gov/ref/dataset" in resp.text
        assert "RefModel" in resp.text
        assert "datasets/gov/orphan/dataset" not in resp.text
        assert "Orphan" not in resp.text

    @pytest.mark.django_db
    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_structure_export_dependent_models__no_pk_included_but_no_traversal(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)

        orphan_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "20,datasets/gov/orphan/dataset,,,,,,,,,,,,,,,,,\n"
            "21,,,,OrphanModel,,,id,,,,,,,,,,,\n"
            "22,,,,,id,integer,,,,5,,,open,dct:identifier,,,,\n"
        )
        self._create_manifest(
            orphan_manifest,
            "Orphan Dataset",
            "Should NOT be included - no path through no-PK model",
            whitelisted_names=["datasets/gov/orphan/"],
        )

        ref_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "10,datasets/gov/ref/dataset,,,,,,,,,,,,,,,,,\n"
            "11,,,,NoPkModel,,,,,,,,,,,,,,\n"  # No PK defined (empty ref column)
            "12,,,,,id,integer,,,,5,,,open,dct:identifier,,,,\n"
            "13,,,,,title,string,,,,5,,,open,dct:title,,,,\n"
            "14,,,,,orphan_ref,ref,/datasets/gov/orphan/dataset/OrphanModel,,,5,,,open,dct:orphan,,,,\n"
        )
        self._create_manifest(
            ref_manifest, "Ref Dataset", "Has no PK, refs to orphan", whitelisted_names=["datasets/gov/ref/"]
        )

        main_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,\n"
            "2,,,,MainModel,,,id,,,,,,,,,,,\n"
            "3,,,,,id,integer,,,,5,,,open,dct:identifier,,,,\n"
            "4,,,,,no_pk_ref,ref,/datasets/gov/ref/dataset/NoPkModel,,,5,,,open,dct:ref,,,,\n"
        )
        main_dataset = self._create_manifest(
            main_manifest, "Main Dataset", "Root", whitelisted_names=["datasets/gov/main/"]
        )

        resp = app.get(reverse("dataset-structure-export", args=[main_dataset.pk, main_dataset.latest_version().pk]))

        assert "datasets/gov/ref/dataset" in resp.text
        assert "NoPkModel" in resp.text

        assert "datasets/gov/orphan/dataset" not in resp.text
        assert "OrphanModel" not in resp.text

        lines = resp.text.split("\r\n")
        no_pk_model_line = [line for line in lines if "NoPkModel" in line][0]
        assert no_pk_model_line == "11,,,,NoPkModel,,,,,,,,,,develop,,,,,,"

    @pytest.mark.django_db
    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_structure_export_dependent_models__base_then_pk_ref(self, app: DjangoTestApp):
        """Recursion must continue from a base hop: our model -> base in DS2 -> DS2 model
        has a PK property referencing DS3 -> DS3 model is also exported as a dependency."""
        user = UserFactory(is_staff=True)
        app.set_user(user)

        leaf_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "30,datasets/gov/leaf/dataset,,,,,,,,,,,,,,,,,\n"
            "31,,,,LeafModel,,,id,,,,,,,,,,,\n"
            "32,,,,,id,integer,,,,5,,,open,dct:identifier,,,,\n"
        )
        leaf_dataset = self._create_manifest(
            leaf_manifest,
            "Leaf Dataset",
            "Reached transitively via base + PK ref",
            whitelisted_names=["datasets/gov/leaf/"],
        )
        leaf_version = leaf_dataset.latest_version()
        leaf_version.status = VersionStatus.STABLE
        leaf_version.save()

        base_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "20,datasets/gov/base/dataset,,,,,,,,,,,,,,,,,\n"
            '21,,,,BaseModel,,,"id, leaf",,,,,,,,,,,\n'
            "22,,,,,id,integer,,,,5,,,open,dct:identifier,,,,\n"
            "23,,,,,leaf,ref,/datasets/gov/leaf/dataset/LeafModel,,,5,,,open,dct:leaf,,,,\n"
        )
        base_dataset = self._create_manifest(
            base_manifest,
            "Base Dataset",
            "Used as base by main dataset's model",
            whitelisted_names=["datasets/gov/base/"],
        )
        base_version = base_dataset.latest_version()
        base_version.status = VersionStatus.STABLE
        base_version.save()

        main_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,\n"
            "2,,,datasets/gov/base/dataset/BaseModel,,,,,,,,,,,,,,,\n"
            "3,,,,MainModel,,,id,,,,,,,,,,,\n"
            "4,,,,,id,integer,,,,5,,,open,dct:identifier,,,,\n"
            ",,,/,,,,,,,,,,,,,,,\n"
        )
        main_dataset = self._create_manifest(
            main_manifest, "Main Dataset", "Root", whitelisted_names=["datasets/gov/main/"]
        )

        resp = app.get(reverse("dataset-structure-export", args=[main_dataset.pk, main_dataset.latest_version().pk]))

        assert "datasets/gov/base/dataset" in resp.text
        assert "BaseModel" in resp.text
        assert "datasets/gov/leaf/dataset" in resp.text
        assert "LeafModel" in resp.text

    @pytest.mark.django_db
    @pytest.mark.xfail(strict=True, reason="dependency documents missing from Manifest (task 54, section 5)")
    def test_structure_export_dependent_models__base_of_a_base(self, app: DjangoTestApp):
        """Two base hops compose: our model -> base in DS2 -> that DS2 model has its own
        base in DS3 -> DS3 model is exported as a transitive dependency."""
        user = UserFactory(is_staff=True)
        app.set_user(user)

        grandparent_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "40,datasets/gov/grand/dataset,,,,,,,,,,,,,,,,,\n"
            "41,,,,GrandparentModel,,,id,,,,,,,,,,,\n"
            "42,,,,,id,integer,,,,5,,,open,dct:identifier,,,,\n"
        )
        grandparent_dataset = self._create_manifest(
            grandparent_manifest,
            "Grandparent Dataset",
            "Base of the base; must still appear",
            whitelisted_names=["datasets/gov/grand/"],
        )
        grandparent_version = grandparent_dataset.latest_version()
        grandparent_version.status = VersionStatus.STABLE
        grandparent_version.save()

        parent_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "30,datasets/gov/parent/dataset,,,,,,,,,,,,,,,,,\n"
            "31,,,datasets/gov/grand/dataset/GrandparentModel,,,,,,,,,,,,,,,\n"
            "32,,,,ParentModel,,,id,,,,,,,,,,,\n"
            "33,,,,,id,integer,,,,5,,,open,dct:identifier,,,,\n"
            ",,,/,,,,,,,,,,,,,,,\n"
        )
        parent_dataset = self._create_manifest(
            parent_manifest,
            "Parent Dataset",
            "Used as base by main dataset's model",
            whitelisted_names=["datasets/gov/parent/"],
        )
        parent_version = parent_dataset.latest_version()
        parent_version.status = VersionStatus.STABLE
        parent_version.save()

        main_manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/main/dataset,,,,,,,,,,,,,,,,,\n"
            "2,,,datasets/gov/parent/dataset/ParentModel,,,,,,,,,,,,,,,\n"
            "3,,,,ChildModel,,,id,,,,,,,,,,,\n"
            "4,,,,,id,integer,,,,5,,,open,dct:identifier,,,,\n"
            ",,,/,,,,,,,,,,,,,,,\n"
        )
        main_dataset = self._create_manifest(
            main_manifest, "Main Dataset", "Root", whitelisted_names=["datasets/gov/main/"]
        )

        resp = app.get(reverse("dataset-structure-export", args=[main_dataset.pk, main_dataset.latest_version().pk]))

        assert "datasets/gov/parent/dataset" in resp.text
        assert "ParentModel" in resp.text
        assert "datasets/gov/grand/dataset" in resp.text
        assert "GrandparentModel" in resp.text


@pytest.mark.django_db
@patch("vitrina.structure.views.SPINTA_SERVER_URL", "https://get.data.gov.lt")
def test_model_data_download_redirects_to_spinta(app: DjangoTestApp):
    version = VersionFactory()
    dataset = version.dataset
    _data_model(version, [("prop", "string")])
    url = reverse("model-data", args=[dataset.pk, version.pk, "TestModel"])
    resp = app.get(f"{url}?format=csv")
    assert resp.status_code == 302
    assert resp.location == "https://get.data.gov.lt/test/dataset/TestModel/:format/csv"


@pytest.mark.django_db
@patch("vitrina.structure.views.SPINTA_SERVER_URL", "https://get.data.gov.lt")
def test_model_data_download_select_reaches_spinta_verbatim(app: DjangoTestApp):
    version = VersionFactory()
    dataset = version.dataset
    _data_model(version, [("prop", "string")])
    url = reverse("model-data", args=[dataset.pk, version.pk, "TestModel"])
    resp = app.get(f"{url}?format=csv&select(_id,kodas,pavadinimas,isregistruotas,veikla,iregistruotas)")
    assert resp.status_code == 302
    assert resp.location == (
        "https://get.data.gov.lt/test/dataset/TestModel/:format/csv"
        "?select(_id,kodas,pavadinimas,isregistruotas,veikla,iregistruotas)"
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "rql",
    [
        "select(prop)",
        "sort(-prop)",
        "limit(10)",
        "count()",
        "prop>5",
        'prop="abc"',
        "select(_id,prop)&sort(prop)&prop>5",
    ],
)
@patch("vitrina.structure.views.SPINTA_SERVER_URL", "https://get.data.gov.lt")
def test_model_data_download_preserves_rql_query(app: DjangoTestApp, rql):
    version = VersionFactory()
    dataset = version.dataset
    _data_model(version, [("prop", "string")])
    url = reverse("model-data", args=[dataset.pk, version.pk, "TestModel"])
    resp = app.get(f"{url}?format=csv&{rql}")
    assert resp.status_code == 302
    assert unquote(resp.location) == f"https://get.data.gov.lt/test/dataset/TestModel/:format/csv?{rql}"


@pytest.mark.django_db
@patch("vitrina.structure.views.SPINTA_SERVER_URL", "https://get.data.gov.lt")
def test_model_data_download_encodes_delimiter_in_filter_value(app: DjangoTestApp):
    version = VersionFactory()
    dataset = version.dataset
    _data_model(version, [("prop", "string")])
    url = reverse("model-data", args=[dataset.pk, version.pk, "TestModel"])
    resp = app.get(f"{url}?format=csv&prop=%22A%26B%22")
    assert resp.status_code == 302
    assert resp.location == "https://get.data.gov.lt/test/dataset/TestModel/:format/csv?prop=%22A%26B%22"
    assert unquote(resp.location) == 'https://get.data.gov.lt/test/dataset/TestModel/:format/csv?prop="A&B"'


@pytest.mark.django_db
def test_model_data_download_invalid_format_no_redirect(app: DjangoTestApp):
    version = VersionFactory()
    dataset = version.dataset
    _data_model(version, [("prop", "string")])
    url = reverse("model-data", args=[dataset.pk, version.pk, "TestModel"])
    resp = app.get(f"{url}?format=exe")
    assert resp.status_code == 200


@pytest.mark.django_db
def test_api_view_encodes_delimiter_in_filter_value(app: DjangoTestApp):
    version = VersionFactory()
    dataset = version.dataset
    _data_model(version, [("prop", "string")])
    with patch("vitrina.structure.services.requests.get") as mock_get:
        data = {"_data": [{"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "prop": "test"}]}
        mock_get.return_value = Mock(content=json.dumps(data))
        resp = app.get(f"{reverse('getall-api', args=[dataset.pk, version.pk, 'TestModel'])}?prop=%22A%26B%22")
    assert resp.context["query_params"] == 'prop="A%26B"'
    assert resp.context["data_url"].endswith('?prop="A%26B"')


class TestStructureUMLviews(BaseTestCreateManifest):
    MANIFEST = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "4,,,,Licence,,,,,,,,,,,,,,\n"
        "5,,,,,id,integer,,,,,,,,,,,,\n"
    )

    def _setup_uml(self, app: DjangoTestApp, **uml_kwargs):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
        structure = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=self.MANIFEST)), dataset=dataset
        )
        structure.dataset.current_structure = structure
        structure.dataset.save()
        version = import_structure(structure)
        UMLDiagramFactory(metadata_version=version, **uml_kwargs)
        return structure, version

    def test_uml_initiated(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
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
        dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
        structure = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
        )
        structure.dataset.current_structure = structure
        structure.dataset.save()
        version = import_structure(structure)
        assert not UMLDiagram.objects.filter(metadata_version=version).exists()

        with patch("vitrina.structure.tasks.update_uml_diagram.delay") as mock_task:
            response = app.get(reverse("dataset-structure-uml-view", args=[structure.dataset.pk, version.pk]))
            mock_task.assert_called_once()
        assert response.status_code == 200
        uml_diagram = UMLDiagram.objects.get(metadata_version=version)
        assert uml_diagram.status == UMLDiagramStatus.PENDING

    def test_uml_with_errors(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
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
        dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
        structure = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
        )
        structure.dataset.current_structure = structure
        structure.dataset.save()
        version = import_structure(structure)
        error_message = "Failed task error message"
        UMLDiagramFactory(
            metadata_version=version,
            status=UMLDiagramStatus.FAILED,
            error_message=error_message,
        )

        response = app.get(reverse("dataset-structure-uml-view", args=[structure.dataset.pk, version.pk]))

        assert response.status_code == 200
        assert error_message in response.text

    @pytest.mark.parametrize("expanded", (True, False))
    def test_uml_view(self, app: DjangoTestApp, expanded: bool):
        user = UserFactory(is_staff=True)
        app.set_user(user)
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
        dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
        structure = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
        )
        structure.dataset.current_structure = structure
        structure.dataset.save()
        version = import_structure(structure)
        mermaid = generate_mermaid_diagram(structure.dataset, version)

        UMLDiagramFactory(metadata_version=version, status=UMLDiagramStatus.UP_TO_DATE, mermaid=mermaid)

        url_params = "?expanded" if expanded else ""
        response = app.get(reverse("dataset-structure-uml-view", args=[structure.dataset.pk, version.pk]) + url_params)

        assert response.status_code == 200
        assert "securityLevel: 'antiscript'" in response.text
        assert "securityLevel: 'loose'" not in response.text
        block = re.search(
            r'<script id="mermaid-source" type="application/json">(.*?)</script>',
            response.text,
            re.S,
        )
        assert block, "mermaid json_script block not found"
        assert json.loads(block.group(1)) == mermaid
        expected_template = "uml_diagram_expanded.html" if expanded else "uml_diagram.html"
        assert any(expected_template in template.name for template in response.templates)

    def test_uml_download_mmd(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
            "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
            "4,,,,Licence,,,,,,,,,,,,,,\n"
            "5,,,,,id,integer,,,,,,,,,,,,\n"
            ",,,,,,,,,,,,,,,,,,\n"
            "7,,,,Catalog,,,,,,,,,,,,,,\n"
            "8,,,,,id,integer,,,,,,,,,,,,\n"
        )
        dataset = DatasetFactory(metadata="datasets/gov/ivpk/adp")
        structure = DatasetStructureFactory(
            file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)), dataset=dataset
        )
        structure.dataset.current_structure = structure
        structure.dataset.save()
        version = import_structure(structure)
        mermaid = generate_mermaid_diagram(structure.dataset, version)
        UMLDiagramFactory(metadata_version=version, status=UMLDiagramStatus.UP_TO_DATE, mermaid=mermaid)

        response = app.get(
            reverse("dataset-structure-uml-view", args=[structure.dataset.pk, version.pk]) + "?download=mmd"
        )

        assert response.status_code == 200
        assert response["Content-Type"] == "text/plain; charset=utf-8"
        expected_filename = structure.dataset.name.split("/")[-1]
        assert response["Content-Disposition"] == f'attachment; filename="{expected_filename}.mmd"'
        assert response.body.decode() == mermaid

    @pytest.mark.parametrize("expanded", [True, False])
    def test_uml_view_outdated_triggers_regenerate(self, app: DjangoTestApp, expanded: bool):
        structure, version = self._setup_uml(app, status=UMLDiagramStatus.OUTDATED)
        url_params = "?expanded" if expanded else ""

        with patch("vitrina.structure.tasks.update_uml_diagram.delay") as mock_task:
            response = app.get(
                reverse("dataset-structure-uml-view", args=[structure.dataset.pk, version.pk]) + url_params
            )
            mock_task.assert_called_once()

        assert response.status_code == 200
        expected_template = "uml_diagram_expanded.html" if expanded else "uml_diagram.html"
        assert any(expected_template in template.name for template in response.templates)
        uml_diagram = UMLDiagram.objects.get(metadata_version=version)
        assert uml_diagram.status == UMLDiagramStatus.PENDING

    @pytest.mark.parametrize("expanded", [True, False])
    def test_uml_view_pending_does_not_retrigger_regenerate(self, app: DjangoTestApp, expanded: bool):
        structure, version = self._setup_uml(app, status=UMLDiagramStatus.PENDING)
        url_params = "?expanded" if expanded else ""

        with patch("vitrina.structure.tasks.update_uml_diagram.delay") as mock_task:
            response = app.get(
                reverse("dataset-structure-uml-view", args=[structure.dataset.pk, version.pk]) + url_params
            )
            mock_task.assert_not_called()

        assert response.status_code == 200
        expected_template = "uml_diagram_expanded.html" if expanded else "uml_diagram.html"
        assert any(expected_template in template.name for template in response.templates)
        uml_diagram = UMLDiagram.objects.get(metadata_version=version)
        assert uml_diagram.status == UMLDiagramStatus.PENDING

    @pytest.mark.parametrize("expanded", [True, False])
    def test_uml_view_failed_renders_error_message(self, app: DjangoTestApp, expanded: bool):
        error_message = "klaida generuojant diagramą"
        structure, version = self._setup_uml(app, status=UMLDiagramStatus.FAILED, error_message=error_message)
        url_params = "?expanded" if expanded else ""

        response = app.get(reverse("dataset-structure-uml-view", args=[structure.dataset.pk, version.pk]) + url_params)

        assert response.status_code == 200
        expected_template = "uml_diagram_expanded.html" if expanded else "uml_diagram.html"
        assert any(expected_template in template.name for template in response.templates)
        assert error_message in response.text

    @pytest.mark.parametrize(
        "status,error_message",
        [
            (UMLDiagramStatus.OUTDATED, None),
            (UMLDiagramStatus.PENDING, None),
            (UMLDiagramStatus.FAILED, "klaida"),
        ],
    )
    def test_uml_download_mmd_skipped_when_not_up_to_date(
        self, app: DjangoTestApp, status: str, error_message: str | None
    ):
        structure, version = self._setup_uml(app, status=status, error_message=error_message)

        with patch("vitrina.structure.tasks.update_uml_diagram.delay"):
            response = app.get(
                reverse("dataset-structure-uml-view", args=[structure.dataset.pk, version.pk]) + "?download=mmd"
            )

        assert response.status_code == 200
        assert "text/html" in response["Content-Type"]
        assert "attachment" not in response.headers.get("Content-Disposition", "")


class TestModelScopeCreate:
    def test_success(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        version = VersionFactory()
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )

        mirror_legacy_structure(version)
        form = app.get(reverse("model-scope-create", args=[dataset.pk, version.pk, "TestModel"])).forms["property-form"]
        form["ref"] = "test_scope"
        form["prepare"] = "open"
        resp = form.submit()

        assert resp.status_code == HTTPStatus.FOUND
        assert model.model_scopes.count() == 1
        scope = model.model_scopes.first()
        element = _scope_element_of(version, scope)
        assert (element.ref, element.prepare) == ("test_scope", "open")
        assert not metadata_of(scope).exists()

    def test_permission_denied(self, app: DjangoTestApp):
        user = UserFactory(is_staff=False)
        app.set_user(user)
        version = VersionFactory()
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )

        mirror_legacy_structure(version)
        resp = app.get(
            reverse("model-scope-create", args=[dataset.pk, version.pk, "TestModel"]),
            expect_errors=True,
        )
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert model.model_scopes.count() == 0

    @pytest.mark.parametrize("status", [s for s in VersionStatus.values if s != VersionStatus.DRAFT])
    def test_non_draft_version(self, app: DjangoTestApp, status: str):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        version = VersionFactory(status=status)
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )
        url = reverse("model-scope-create", args=[dataset.pk, version.pk, "TestModel"])

        mirror_legacy_structure(version)
        get_resp = app.get(url)
        post_resp = app.post(
            url, {"dataset_id": dataset.pk, "model_id": model.pk, "ref": "test_scope", "prepare": "open"}
        )

        assert get_resp.status_code == HTTPStatus.FOUND
        assert post_resp.status_code == HTTPStatus.FOUND
        assert model.model_scopes.count() == 0

    def test_requires_login(self, app: DjangoTestApp):
        version = VersionFactory()
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )

        mirror_legacy_structure(version)
        resp = app.get(reverse("model-scope-create", args=[dataset.pk, version.pk, "TestModel"]))
        assert resp.status_code == HTTPStatus.FOUND
        assert model.model_scopes.count() == 0


def _mirror_scope(version, scope_meta: Metadata, ref: str = "test_scope") -> None:
    """The scope row of a legacy scope, with the uuid of its `Metadata` (the views resolve the scope by name, D-008)."""
    model_meta = Metadata.objects.get(metadata_version=version, content_type=ContentType.objects.get_for_model(Model))
    element = ModelScopeElement.objects.create(
        uuid=str(scope_meta.uuid), name=ref, ref=ref, model_uuid=str(model_meta.uuid), prepare="open"
    )
    add_element(version, element, str(scope_meta.uuid), parent_uuid=str(model_meta.uuid))


def _scope_element_of(version, scope: ModelScope) -> ModelScopeElement:
    """The scope row of the legacy `scope` in `version`: the element the scope views write (D-076)."""
    row = VersionElement.objects.get(
        version=version,
        element_type=ContentType.objects.get_for_model(ModelScopeElement),
        uuid=scope.element_uuid,
        current_id__isnull=False,
    )
    return row.current


def _scope_setup(version, model, ref: str = "test_scope", prepare: str = "open") -> ModelScope:
    """A legacy scope of `model` with its `Metadata` row, and the element rows the scope views read."""
    dataset = version.dataset
    scope = ModelScopeFactory(model=model, metadata_version=version)
    scope_meta = MetadataFactory(
        content_type=ContentType.objects.get_for_model(ModelScope),
        object_id=scope.pk,
        dataset=dataset,
        ref=ref,
        prepare=prepare,
        metadata_version=version,
    )
    scope.element_uuid = str(scope_meta.uuid)  # the key the views find the legacy row by (D-076)
    scope.save()
    mirror_legacy_structure(version)
    _mirror_scope(version, scope_meta, ref)
    return scope


class TestModelScopeUpdate:
    def test_success(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        version = VersionFactory()
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )
        scope = _scope_setup(version, model)

        form = app.get(reverse("model-scope-update", args=[dataset.pk, version.pk, "TestModel", "test_scope"])).forms[
            "property-form"
        ]
        form["ref"] = "updated_scope"
        form["prepare"] = "closed"
        resp = form.submit()

        assert resp.status_code == HTTPStatus.FOUND
        element = _scope_element_of(version, scope)
        assert (element.ref, element.prepare) == ("updated_scope", "closed")

    def test_permission_denied(self, app: DjangoTestApp):
        user = UserFactory(is_staff=False)
        app.set_user(user)
        version = VersionFactory()
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )
        scope = _scope_setup(version, model)

        resp = app.get(
            reverse("model-scope-update", args=[dataset.pk, version.pk, "TestModel", "test_scope"]),
            expect_errors=True,
        )
        assert resp.status_code == 403
        assert metadata_of(scope).first().ref == "test_scope"

    @pytest.mark.parametrize("status", [s for s in VersionStatus.values if s != VersionStatus.DRAFT])
    def test_non_draft_version(self, app: DjangoTestApp, status: str):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        version = VersionFactory(status=status)
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )
        scope = _scope_setup(version, model)
        url = reverse("model-scope-update", args=[dataset.pk, version.pk, "TestModel", "test_scope"])

        get_resp = app.get(url)
        post_resp = app.post(
            url, {"dataset_id": dataset.pk, "model_id": model.pk, "ref": "updated_scope", "prepare": "closed"}
        )

        assert get_resp.status_code == HTTPStatus.FOUND
        assert post_resp.status_code == HTTPStatus.FOUND
        assert metadata_of(scope).first().ref == "test_scope"


class TestModelScopeDelete:
    def test_success(self, app: DjangoTestApp):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        version = VersionFactory()
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )
        scope = _scope_setup(version, model)
        scope_metadata = metadata_of(scope).first()

        resp = app.post(reverse("model-scope-delete", args=[dataset.pk, version.pk, "TestModel", "test_scope"]))

        assert resp.status_code == HTTPStatus.FOUND
        assert not ModelScope.objects.filter(pk=scope.pk).exists()
        assert Metadata.objects.filter(pk=scope_metadata.pk).exists()  # no `GenericRelation` (D-080): the row stays

    def test_permission_denied(self, app: DjangoTestApp):
        user = UserFactory(is_staff=False)
        app.set_user(user)
        version = VersionFactory()
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )
        scope = _scope_setup(version, model)

        resp = app.post(
            reverse("model-scope-delete", args=[dataset.pk, version.pk, "TestModel", "test_scope"]),
            expect_errors=True,
        )

        assert resp.status_code == 403
        assert ModelScope.objects.filter(pk=scope.pk).exists()

    def test_requires_login(self, app: DjangoTestApp):
        version = VersionFactory()
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )
        scope = _scope_setup(version, model)

        resp = app.post(reverse("model-scope-delete", args=[dataset.pk, version.pk, "TestModel", "test_scope"]))

        assert resp.status_code == HTTPStatus.FOUND
        assert ModelScope.objects.filter(pk=scope.pk).exists()

    @pytest.mark.parametrize("status", [s for s in VersionStatus.values if s != VersionStatus.DRAFT])
    def test_non_draft_version(self, app: DjangoTestApp, status: str):
        user = UserFactory(is_staff=True)
        app.set_user(user)
        version = VersionFactory(status=status)
        dataset = version.dataset
        model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid="m-1")
        MetadataFactory(
            uuid="m-1",
            content_type=ContentType.objects.get_for_model(Model),
            object_id=model.pk,
            dataset=dataset,
            name="dataset/TestModel",
            metadata_version=version,
        )
        scope = _scope_setup(version, model)

        post_resp = app.post(reverse("model-scope-delete", args=[dataset.pk, version.pk, "TestModel", "test_scope"]))

        assert post_resp.status_code == HTTPStatus.FOUND
        assert ModelScope.objects.filter(pk=scope.pk).exists()


class TestExportNotWritable(BaseTestCreateManifest):
    @pytest.mark.parametrize("url_name", ["dataset-structure-export", "dataset-structure-export-openapi"])
    def test_export__409_when_spinta_cannot_write_the_manifest(self, app: DjangoTestApp, url_name: str):
        app.set_user(UserFactory(is_staff=True))
        manifest = (
            "id,dataset,resource,base,model,property,type,ref,source,prepare,level,status,visibility,access,uri,eli,title,description,count\n"
            "1,datasets/gov/ivpk/dataset,,,,,,,,,,,,,,,,,\n"
            ",,,,Country,,,,,,,,,,,,,,\n"
            ",,,,,id,integer,,,,5,,,open,dct:identifier,,Identifikatorius,,\n"
        )
        dataset = self._create_manifest(manifest, "Dataset", "Dataset")
        version = dataset.latest_version()
        build_manifest(version)
        doc = Manifest.objects.get(version=version).document
        next(iter(doc["property"].values()))["given"]["type"] = "nosuchtype"
        Manifest.objects.filter(version=version).update(document=doc)

        response = app.get(reverse(url_name, args=[dataset.pk, version.pk]), expect_errors=True)

        assert response.status_code == HTTPStatus.CONFLICT


@pytest.mark.django_db
def test_dataset_structure_lists_the_models_of_the_version_from_the_element_rows(app: DjangoTestApp):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "datasets/x/Person", title="Asmuo")
    add_property(version, "p-1", "m-1", "id", access="public")

    resp = app.get(reverse("dataset-structure", args=[dataset.pk, version.pk]))

    assert [row.full_name for row in resp.context["models"]] == ["datasets/x/Person"]
    assert resp.context["models"][0].title == "Asmuo"
    assert (
        reverse("model-structure", kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "Person"}) in resp.text
    )


@pytest.mark.django_db
def test_dataset_structure_shows_the_model_of_the_version_it_is_given(app: DjangoTestApp):
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    add_model(draft, "m-1", "x/Person", title="Juodraštis")
    add_property(draft, "p-1", "m-1", "id", access="public")
    add_model(released, "m-1", "x/Person", title="Išleista")
    add_property(released, "p-1", "m-1", "id", access="public")

    resp = app.get(reverse("dataset-structure", args=[dataset.pk, released.pk]))

    assert [row.title for row in resp.context["models"]] == ["Išleista"]


@pytest.mark.django_db
def test_dataset_structure_hides_a_model_without_public_access_from_anonymous(app: DjangoTestApp):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Private")
    add_property(version, "p-1", "m-1", "id", access="private")
    add_model(version, "m-2", "x/Open")
    add_property(version, "p-2", "m-2", "id", access="public")

    resp = app.get(reverse("dataset-structure", args=[dataset.pk, version.pk]))

    assert [row.full_name for row in resp.context["models"]] == ["x/Open"]


@pytest.mark.django_db
def test_dataset_structure_shows_the_base_status_level_and_uri_of_the_model_row(app: DjangoTestApp):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    StatusFactory(codename="develop")
    prefix = PrefixElement.objects.create(uuid="pre-1", name="dct", uri="http://purl.org/dc/terms/")
    add_element(version, prefix, "pre-1")
    add_model(version, "m-1", "x/Person", title="Asmuo", status="develop", uri="dct:Person")
    add_property(version, "p-1", "m-1", "id", access="public")
    add_model(version, "m-2", "x/Child", implied={"level": 4})
    add_property(version, "p-2", "m-2", "id", access="public")
    base = BaseElement.objects.create(uuid="b-1", name="x/Person", model_uuid="m-2")
    add_element(version, base, "b-1", parent_uuid="m-2")

    resp = app.get(reverse("dataset-structure", args=[dataset.pk, version.pk]))

    person = reverse("model-structure", kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "Person"})
    assert resp.html.find("a", href="http://purl.org/dc/terms/Person") is not None
    assert resp.html.find("a", href=person) is not None
    assert resp.html.find(class_="u-status-develop") is not None
    assert resp.html.find(attrs={"data-tooltip": "Apskaičiuotas brandos lygis"}) is not None


@pytest.mark.django_db
def test_dataset_history_tabs_point_at_the_model_of_the_element_rows(app: DjangoTestApp):
    version = VersionFactory()
    dataset = version.dataset
    add_model(version, "m-1", "test/dataset/TestModel")
    add_property(version, "p-1", "m-1", "prop", access="public")

    resp = app.get(reverse("dataset-structure-history", args=[dataset.pk, version.pk]))

    assert resp.html.find(id="data_tab")["href"] == reverse(
        "model-data", kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "TestModel"}
    )


@pytest.mark.django_db
def test_dataset_history_uses_the_version_it_is_given_for_a_shared_model_name(app: DjangoTestApp):
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    add_model(draft, "m-1", "x/Person", title="Juodraštis")
    add_property(draft, "p-1", "m-1", "id", access="public")
    add_model(released, "m-1", "x/Person", title="Išleista")
    add_property(released, "p-1", "m-1", "id", access="public")

    resp = app.get(reverse("dataset-structure-history", args=[dataset.pk, released.pk]))

    assert resp.html.find(id="data_tab")["href"] == reverse(
        "model-data", kwargs={"pk": dataset.pk, "version_id": released.pk, "model": "Person"}
    )


@pytest.mark.django_db
def test_dataset_history_lists_only_the_public_models_for_a_public_user(app: DjangoTestApp):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Aaa")
    add_property(version, "p-1", "m-1", "id", access="private")
    add_model(version, "m-2", "x/Open")
    add_property(version, "p-2", "m-2", "id", access="public")

    resp = app.get(reverse("dataset-structure-history", args=[dataset.pk, version.pk]))

    assert resp.html.find(id="data_tab")["href"] == reverse(
        "model-data", kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "Open"}
    )


def _history_entries(resp) -> list[tuple[str, str | None]]:
    return [obj for entry in resp.context["history"] for obj in entry["action"]["objects"]]


@pytest.mark.django_db
def test_dataset_history_lists_the_entries_of_the_model_rows_of_the_version_given(app: DjangoTestApp):
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    with create_revision():
        add_model(draft, "m-1", "x/Person")
        add_property(draft, "p-1", "m-1", "id", access="public")
    with create_revision():
        add_model(released, "m-1", "x/Person")
        add_property(released, "p-1", "m-1", "id", access="public")

    resp = app.get(reverse("dataset-structure-history", args=[dataset.pk, released.pk]))

    model_urls = {url for name, url in _history_entries(resp) if name == "x/Person"}
    assert model_urls == {
        reverse("model-structure", kwargs={"pk": dataset.pk, "version_id": released.pk, "model": "Person"})
    }


@pytest.mark.django_db
def test_dataset_history_lists_the_entries_of_the_public_rows_for_a_public_user(app: DjangoTestApp):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    with create_revision():
        add_model(version, "m-1", "x/Aaa")
        add_property(version, "p-1", "m-1", "secret", access="private")
        add_model(version, "m-2", "x/Open")
        add_property(version, "p-2", "m-2", "code", access="public")

    resp = app.get(reverse("dataset-structure-history", args=[dataset.pk, version.pk]))

    names = {name for name, _ in _history_entries(resp)}
    assert {"x/Open", "code"} <= names
    assert names.isdisjoint({"x/Aaa", "secret"})


def _legacy_structure_types() -> list[ContentType]:
    """The content types of the legacy model and property rows, whose `Metadata` the element pages must not read."""
    return [ContentType.objects.get_for_model(Model), ContentType.objects.get_for_model(Property)]


def _model_page(version) -> str:
    return reverse("model-structure", kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Person"})


@pytest.mark.django_db
def test_model_structure_shows_the_values_of_the_model_element_row(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    StatusFactory(codename="develop")
    add_model(
        version,
        "m-1",
        "x/Person",
        title="Asmuo",
        level_given=3,
        status="develop",
        visibility="package",
        eli="https://a.example/law",
    )
    add_property(version, "p-1", "m-1", "id", access="public", type="integer", required=True)

    resp = app.get(_model_page(version))

    model = resp.context["model"]
    assert model.title == "Asmuo"
    assert model.shown_level.value == 3
    assert model.shown_status.value.codename == "develop"
    assert model.shown_visibility.value == 2
    assert resp.html.find(class_="u-status-develop") is not None
    assert resp.html.find("a", href="https://a.example/law") is not None
    assert not Metadata.objects.filter(content_type__in=_legacy_structure_types()).exists()


@pytest.mark.django_db
def test_model_structure_resolves_the_model_by_name_in_the_version_given(app: DjangoTestApp):
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    add_model(draft, "m-1", "x/Person", title="Juodraštis")
    add_property(draft, "p-1", "m-1", "id", access="public")
    add_model(released, "m-1", "x/Person", title="Išleista")
    add_property(released, "p-1", "m-1", "id", access="public")

    resp = app.get(reverse("model-structure", kwargs={"pk": dataset.pk, "version_id": released.pk, "model": "Person"}))

    assert resp.context["model"].title == "Išleista"
    assert resp.context["model"].version == released


@pytest.mark.django_db
def test_model_structure_lists_the_properties_of_the_version_from_the_element_rows(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "id", access="public", type="integer")
    add_property(version, "p-2", "m-1", "name", access="public", type="string")

    resp = app.get(_model_page(version))

    assert [prop.name for prop in resp.context["props_without_base"]] == ["id", "name"]
    assert resp.context["props_without_base"][0].type == "integer"


@pytest.mark.django_db
def test_model_structure_hides_a_private_property_from_anonymous(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "secret", access="private")
    add_property(version, "p-2", "m-1", "code", access="public")

    resp = app.get(_model_page(version))

    assert [prop.name for prop in resp.context["props_without_base"]] == ["code"]


@pytest.mark.django_db
def test_model_structure_marks_a_status_inherited_from_the_base_model(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    StatusFactory(codename="develop")
    add_model(version, "m-1", "x/Person", status="develop")
    add_property(version, "p-1", "m-1", "id", access="public")
    add_model(version, "m-2", "x/Child", implied={"status": "develop"})
    add_property(version, "p-2", "m-2", "id", access="public")
    base = BaseElement.objects.create(uuid="b-1", name="x/Person", model_uuid="m-2")
    add_element(version, base, "b-1", parent_uuid="m-2")

    resp = app.get(
        reverse("model-structure", kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Child"})
    )

    shown = resp.context["model"].shown_status
    assert shown.mark == "base"
    assert shown.base_name == "Person"
    assert shown.base_url == _model_page(version)
    assert resp.html.find("a", href=_model_page(version)) is not None


@pytest.mark.django_db
def test_model_structure_marks_a_derived_uri_with_its_concept(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person", implied={"uri": {"concept": "dct:Person", "object": "http://x.example/P"}})
    add_property(version, "p-1", "m-1", "id", access="public")

    resp = app.get(_model_page(version))

    assert resp.context["model"].shown_uri.value == "dct:Person"
    assert resp.context["model"].shown_uri.mark == "derived"


@pytest.mark.django_db
def test_model_structure_shows_an_implied_level_as_derived_and_a_given_title_without_a_mark(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person", title="Asmuo", implied={"level": 4})
    add_property(version, "p-1", "m-1", "id", access="public")

    resp = app.get(_model_page(version))

    assert resp.context["model"].shown_level.value == 4
    assert resp.context["model"].shown_level.mark == "derived"
    assert resp.context["model"].shown_title.mark is None


@pytest.mark.django_db
def test_model_structure_lists_the_scopes_and_has_no_param_section(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person", is_parameterized=True)
    add_property(version, "p-1", "m-1", "id", access="public")
    scope = ModelScopeElement.objects.create(uuid="s-1", name="Scope", model_uuid="m-1", title="Sritis")
    add_element(version, scope, "s-1", parent_uuid="m-1")

    resp = app.get(_model_page(version))

    assert [row.uuid for row in resp.context["scopes"]] == ["s-1"]
    assert resp.html.find(string="Leidimai") is not None
    assert resp.html.find(string="Parametrai") is None


@pytest.mark.django_db
def test_model_structure_shows_the_base_properties_of_the_base_chain(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "id", access="public", type="integer")
    add_model(version, "m-2", "x/Child")
    add_property(version, "p-2", "m-2", "code", access="public")
    base = BaseElement.objects.create(uuid="b-1", name="x/Person", model_uuid="m-2")
    add_element(version, base, "b-1", parent_uuid="m-2")

    resp = app.get(
        reverse("model-structure", kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Child"})
    )

    [(base_model, base_props)] = resp.context["base_sections"]
    assert base_model.name == "Person"
    assert [prop.name for prop in base_props] == ["id"]


@pytest.mark.django_db
def test_property_structure_shows_the_values_of_the_property_element_row(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    StatusFactory(codename="develop")
    add_model(version, "m-1", "x/Person")
    add_property(
        version,
        "p-1",
        "m-1",
        "id",
        title="Identifikatorius",
        type="string",
        type_args="",
        required=True,
        unique=True,
        level_given=2,
        access="public",
        status="develop",
        visibility="package",
    )

    resp = app.get(
        reverse(
            "property-structure",
            kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Person", "prop": "id"},
        )
    )

    prop = resp.context["prop"]
    assert prop.type == "string"
    assert prop.required is True
    assert prop.unique is True
    assert prop.shown_level.value == 2
    assert prop.access_display == "public"
    assert prop.shown_status.value.codename == "develop"
    assert prop.shown_visibility.value == 2
    assert resp.html.find(class_="u-status-develop") is not None
    assert not Metadata.objects.filter(content_type__in=_legacy_structure_types()).exists()


@pytest.mark.django_db
def test_property_structure_resolves_the_property_by_name_in_the_version_given(app: DjangoTestApp):
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    add_model(draft, "m-1", "x/Person")
    add_property(draft, "p-1", "m-1", "id", title="Juodraštis", access="public")
    add_model(released, "m-1", "x/Person")
    add_property(released, "p-1", "m-1", "id", title="Išleista", access="public")

    resp = app.get(
        reverse(
            "property-structure",
            kwargs={"pk": dataset.pk, "version_id": released.pk, "model": "Person", "prop": "id"},
        )
    )

    assert resp.context["prop"].title == "Išleista"


@pytest.mark.django_db
def test_property_structure_marks_an_access_inherited_from_the_base_property(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "id", access="public")
    add_model(version, "m-2", "x/Child")
    add_property(version, "p-2", "m-2", "id")
    VersionElement.objects.filter(uuid="p-2").update(implied={"access": "public"})
    add_property(version, "p-3", "m-2", "code", access="public")
    base = BaseElement.objects.create(uuid="b-1", name="x/Person", model_uuid="m-2")
    add_element(version, base, "b-1", parent_uuid="m-2")

    user = UserFactory()
    RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(version.dataset),
        object_id=version.dataset.pk,
        user=user,
        role=Representative.OPEN_DATA_MANAGER,
    )
    app.set_user(user)

    resp = app.get(
        reverse(
            "property-structure",
            kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Child", "prop": "id"},
        )
    )

    shown = resp.context["prop"].shown_access
    assert shown.value == 2
    assert shown.mark == "base"
    assert shown.base_url == _model_page(version)


@pytest.mark.django_db
def test_property_structure_shows_the_ref_model_and_its_keys(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person")
    add_property(
        version, "p-1", "m-1", "country", type="ref", ref="x/Country", ref_props="code, title", access="public"
    )
    add_model(version, "m-2", "x/Country")
    add_property(version, "p-2", "m-2", "code", access="public")

    resp = app.get(
        reverse(
            "property-structure",
            kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Person", "prop": "country"},
        )
    )

    country = reverse(
        "model-structure", kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Country"}
    )
    assert resp.context["prop"].ref_model.name == "Country"
    assert resp.html.find("a", href=country) is not None
    assert resp.context["prop"].ref_props == ["code", "title"]


@pytest.mark.django_db
def test_property_structure_shows_the_enum_items_of_the_property_element_rows(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "sex", type="string", access="public")
    list_uuid = enum_uuid("p-1", "")
    enum = EnumElement.objects.create(uuid=list_uuid, name="", owner_uuid="p-1")
    add_element(version, enum, list_uuid)
    item = EnumItemElement.objects.create(uuid="i-1", enum_uuid=list_uuid, title="Vyras", visibility="public")
    add_element(version, item, "i-1")

    resp = app.get(
        reverse(
            "property-structure",
            kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Person", "prop": "sex"},
        )
    )

    assert [enum_item.title for enum_item in resp.context["enum_items"]] == ["Vyras"]
    assert "Vyras" in resp.text


@pytest.mark.django_db
def test_property_structure_with_a_private_property_is_not_shown_to_anonymous(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    app.set_user(UserFactory())
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "secret", access="private")

    resp = app.get(
        reverse(
            "property-structure",
            kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Person", "prop": "secret"},
        ),
        expect_errors=True,
    )

    assert resp.status_code == HTTPStatus.FORBIDDEN


def _graph_post(app: DjangoTestApp, version, model: str = "Person", prop: str = "id") -> str:
    url = reverse("property-graph", kwargs={"pk": version.dataset.pk, "model": model, "prop": prop})
    data = {"_data": [{"bin": "1", "count": 2}, {"bin": "2", "count": 3}]}
    resp = app.post(f"{url}?version_id={version.pk}", {"data": json.dumps(data)})
    return resp.json["rendered_template"]


@pytest.mark.django_db
def test_property_graph_reads_the_type_of_the_version_given(app: DjangoTestApp):
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    add_model(draft, "m-1", "x/Person")
    add_property(draft, "p-1", "m-1", "id", type="boolean", access="public")
    add_model(released, "m-1", "x/Person")
    add_property(released, "p-1", "m-1", "id", type="integer", access="public")

    released_graph = _graph_post(app, released)
    draft_graph = _graph_post(app, draft)

    assert 'id="chart"' in released_graph
    assert 'id="chart"' not in draft_graph
    assert "progress" in draft_graph


@pytest.mark.django_db
def test_property_graph_with_a_version_of_another_dataset_is_not_found(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    other = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "id", type="integer", access="public")
    url = reverse("property-graph", kwargs={"pk": version.dataset.pk, "model": "Person", "prop": "id"})

    resp = app.post(f"{url}?version_id={other.pk}", {"data": "{}"}, expect_errors=True)

    assert resp.status_code == HTTPStatus.NOT_FOUND


@pytest.mark.django_db
def test_model_history_lists_the_entries_of_the_model_row_and_its_properties(app: DjangoTestApp):
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    with create_revision():
        add_model(draft, "m-1", "x/Person")
        add_property(draft, "p-1", "m-1", "id", access="public")
    with create_revision():
        add_model(released, "m-1", "x/Person")
        add_property(released, "p-1", "m-1", "id", access="public")

    resp = app.get(reverse("model-history", kwargs={"pk": dataset.pk, "version_id": released.pk, "model": "Person"}))

    entries = _history_entries(resp)
    assert ("x/Person", _model_page(released)) in entries
    assert (
        "id",
        reverse(
            "property-structure", kwargs={"pk": dataset.pk, "version_id": released.pk, "model": "Person", "prop": "id"}
        ),
    ) in entries
    assert not any(url and f"/versions/{draft.pk}/" in url for _, url in entries)


@pytest.mark.django_db
def test_model_history_lists_only_the_public_properties_for_anonymous(app: DjangoTestApp):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    with create_revision():
        add_model(version, "m-1", "x/Person")
        add_property(version, "p-1", "m-1", "secret", access="private")
        add_property(version, "p-2", "m-1", "code", access="public")

    resp = app.get(reverse("model-history", kwargs={"pk": dataset.pk, "version_id": version.pk, "model": "Person"}))

    names = {name for name, _ in _history_entries(resp)}
    assert "code" in names
    assert "secret" not in names


@pytest.mark.django_db
def test_property_history_lists_the_entries_of_the_property_row(app: DjangoTestApp):
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    with create_revision():
        add_model(draft, "m-1", "x/Person")
        add_property(draft, "p-1", "m-1", "id", title="Juodraštis", access="public")
    with create_revision():
        add_model(released, "m-1", "x/Person")
        add_property(released, "p-1", "m-1", "id", title="Išleista", access="public")

    resp = app.get(
        reverse(
            "property-history",
            kwargs={"pk": dataset.pk, "version_id": released.pk, "model": "Person", "prop": "id"},
        )
    )

    urls = {url for name, url in _history_entries(resp) if name == "id"}
    assert urls == {
        reverse(
            "property-structure",
            kwargs={"pk": dataset.pk, "version_id": released.pk, "model": "Person", "prop": "id"},
        )
    }


def _data_model(version, props: list[tuple[str, str]]) -> None:
    """The model `TestModel` of the test dataset with the (name, type) properties, all public, as element rows (spec 6.2)."""
    add_model(version, "m-1", "test/dataset/TestModel")
    for index, (name, type_) in enumerate(props, start=1):
        add_property(version, f"p-{index}", "m-1", name, type=type_, access="public")


def _two_versions_of_person():
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    add_model(draft, "m-1", "x/Person", title="Juodraštis")
    add_property(draft, "p-1", "m-1", "id", access="public")
    add_property(draft, "p-2", "m-1", "name", access="public")
    add_model(released, "m-1", "x/Person", title="Išleista")
    add_property(released, "p-1", "m-1", "id", access="public")
    return dataset, draft, released


@pytest.mark.django_db
def test_model_data_resolves_the_model_by_name_in_the_version_given(app: DjangoTestApp):
    dataset, draft, released = _two_versions_of_person()

    resp = app.get(reverse("model-data", args=[dataset.pk, released.pk, "Person"]))

    assert resp.context["model"].title == "Išleista"
    assert resp.context["model"].version == released


@pytest.mark.django_db
def test_model_data_table_resolves_the_model_by_name_in_the_version_given(app: DjangoTestApp):
    dataset, draft, released = _two_versions_of_person()
    data = {"_data": [{"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "id": 1}]}

    resp = app.post(reverse("model-data-table", args=[dataset.pk, released.pk, "Person"]), {"data": json.dumps(data)})

    assert resp.context["model"].version == released
    assert list(resp.context["properties"]) == ["id"]


@pytest.mark.django_db
def test_object_data_resolves_the_model_by_name_in_the_version_given(app: DjangoTestApp):
    dataset, draft, released = _two_versions_of_person()

    resp = app.get(reverse("object-data", args=[dataset.pk, released.pk, "Person", str(uuid.uuid4())]))

    assert resp.context["model"].title == "Išleista"
    assert resp.context["model"].version == released


@pytest.mark.django_db
def test_object_data_table_resolves_the_model_by_name_in_the_version_given(app: DjangoTestApp):
    dataset, draft, released = _two_versions_of_person()
    data = {"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "id": 1}

    resp = app.post(
        reverse("object-data-table", args=[dataset.pk, released.pk, "Person", str(uuid.uuid4())]),
        {"data": json.dumps(data)},
    )

    assert resp.context["model"].version == released
    assert list(resp.context["properties"]) == ["id"]


@pytest.mark.django_db
def test_api_resolves_the_model_by_name_in_the_version_given(app: DjangoTestApp):
    dataset, draft, released = _two_versions_of_person()

    with patch("vitrina.structure.services.requests.get") as mock_get:
        mock_get.return_value = Mock(content=json.dumps({"_data": []}))
        resp = app.get(reverse("getall-api", args=[dataset.pk, released.pk, "Person"]))

    assert resp.context["model"].title == "Išleista"
    assert resp.context["model"].version == released


@pytest.mark.django_db
def test_model_data_lists_only_the_public_models_for_anonymous(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open")
    add_property(version, "p-1", "m-1", "id", access="public")
    add_model(version, "m-2", "x/Secret")
    add_property(version, "p-2", "m-2", "id", access="private")

    resp = app.get(reverse("model-data", args=[version.dataset.pk, version.pk, "Open"]))

    assert [model.name for model in resp.context["models"]] == ["Open"]


@pytest.mark.django_db
def test_model_data_table_hides_a_private_property_from_anonymous(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open")
    add_property(version, "p-1", "m-1", "code", access="public")
    add_property(version, "p-2", "m-1", "secret", access="private")
    data = {"_data": [{"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "code": "a"}]}

    resp = app.post(
        reverse("model-data-table", args=[version.dataset.pk, version.pk, "Open"]), {"data": json.dumps(data)}
    )

    assert list(resp.context["properties"]) == ["code"]


@pytest.mark.django_db
def test_model_data_table_refuses_a_model_without_public_access(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Secret")
    add_property(version, "p-1", "m-1", "id", access="private")
    app.set_user(UserFactory())

    resp = app.post(
        reverse("model-data-table", args=[version.dataset.pk, version.pk, "Secret"]),
        {"data": json.dumps({"_data": []})},
        expect_errors=True,
    )

    assert resp.status_code == HTTPStatus.FORBIDDEN


@pytest.mark.django_db
def test_object_data_lists_only_the_public_models_for_anonymous(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open")
    add_property(version, "p-1", "m-1", "id", access="public")
    add_model(version, "m-2", "x/Secret")
    add_property(version, "p-2", "m-2", "id", access="private")

    resp = app.get(reverse("object-data", args=[version.dataset.pk, version.pk, "Open", str(uuid.uuid4())]))

    assert [model.name for model in resp.context["models"]] == ["Open"]


@pytest.mark.django_db
def test_object_data_table_hides_a_private_property_from_anonymous(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open")
    add_property(version, "p-1", "m-1", "code", access="public")
    add_property(version, "p-2", "m-1", "secret", access="private")
    data = {"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "code": "a"}

    resp = app.post(
        reverse("object-data-table", args=[version.dataset.pk, version.pk, "Open", str(uuid.uuid4())]),
        {"data": json.dumps(data)},
    )

    assert list(resp.context["properties"]) == ["code"]


@pytest.mark.django_db
def test_object_data_table_refuses_a_model_without_public_access(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Secret")
    add_property(version, "p-1", "m-1", "id", access="private")
    app.set_user(UserFactory())

    resp = app.post(
        reverse("object-data-table", args=[version.dataset.pk, version.pk, "Secret", str(uuid.uuid4())]),
        {"data": json.dumps({"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886"})},
        expect_errors=True,
    )

    assert resp.status_code == HTTPStatus.FORBIDDEN


@pytest.mark.django_db
def test_api_lists_only_the_public_models_for_anonymous(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open")
    add_property(version, "p-1", "m-1", "id", access="public")
    add_model(version, "m-2", "x/Secret")
    add_property(version, "p-2", "m-2", "id", access="private")

    with patch("vitrina.structure.services.requests.get") as mock_get:
        mock_get.return_value = Mock(content=json.dumps({"_data": []}))
        resp = app.get(reverse("getall-api", args=[version.dataset.pk, version.pk, "Open"]))

    assert [model.name for model in resp.context["models"]] == ["Open"]


@pytest.mark.django_db
def test_model_data_lists_the_models_by_their_element_visibility(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open", visibility="public")
    add_property(version, "p-1", "m-1", "id", access="public")
    add_model(version, "m-2", "x/Hidden", visibility="private")
    add_property(version, "p-2", "m-2", "id", access="public")

    resp = app.get(reverse("model-data", args=[version.dataset.pk, version.pk, "Open"]))

    assert [model.name for model in resp.context["models"]] == ["Open"]


@pytest.mark.django_db
def test_model_data_table_hides_a_property_by_its_element_visibility(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open")
    add_property(version, "p-1", "m-1", "code", access="public")
    add_property(version, "p-2", "m-1", "internal", access="public", visibility="private")
    data = {"_data": [{"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "code": "a"}]}

    resp = app.post(
        reverse("model-data-table", args=[version.dataset.pk, version.pk, "Open"]), {"data": json.dumps(data)}
    )

    assert list(resp.context["properties"]) == ["code"]


@pytest.mark.django_db
def test_model_data_table_shows_the_type_and_the_key_of_the_element_rows(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open")
    add_property(version, "p-1", "m-1", "id", access="public", type="integer", unique=True)
    add_property(version, "p-2", "m-1", "name", access="public", type="string")
    data = {"_data": [{"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "id": 1, "name": "a"}]}

    resp = app.post(
        reverse("model-data-table", args=[version.dataset.pk, version.pk, "Open"]), {"data": json.dumps(data)}
    )

    soup = BeautifulSoup(resp.json["rendered_template"], "html.parser")
    id_head = soup.find("th", id="id_col_id")
    name_head = soup.find("th", id="name_col_id")
    assert id_head.find("small").get_text(strip=True) == "integer"
    assert id_head.find("i", class_="fa-key") is not None
    assert name_head.find("small").get_text(strip=True) == "string"
    assert name_head.find("i", class_="fa-key") is None


@pytest.mark.django_db
def test_model_data_table_links_a_reference_to_the_model_of_the_version(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open")
    add_property(version, "p-1", "m-1", "owner", access="public", ref="x/Owner")
    add_model(version, "m-2", "x/Owner")
    add_property(version, "p-2", "m-2", "id", access="public")
    data = {"_data": [{"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "owner": None}]}

    resp = app.post(
        reverse("model-data-table", args=[version.dataset.pk, version.pk, "Open"]), {"data": json.dumps(data)}
    )

    soup = BeautifulSoup(resp.json["rendered_template"], "html.parser")
    owner_head = soup.find("th", id="owner_col_id")
    assert owner_head.find("a", href=reverse("model-data", args=[version.dataset.pk, version.pk, "Owner"])) is not None


@pytest.mark.django_db
def test_object_data_table_shows_the_type_of_the_element_rows(app: DjangoTestApp):
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open")
    add_property(version, "p-1", "m-1", "id", access="public", type="integer")
    data = {"_id": "c7d66fa2-a880-443d-8ab5-2ab7f9c79886", "id": 1}

    resp = app.post(
        reverse("object-data-table", args=[version.dataset.pk, version.pk, "Open", str(uuid.uuid4())]),
        {"data": json.dumps(data)},
    )

    soup = BeautifulSoup(resp.json["rendered_template"], "html.parser")
    id_link = soup.find(
        "a",
        href=reverse(
            "property-structure",
            kwargs={"pk": version.dataset.pk, "version_id": version.pk, "model": "Open", "prop": "id"},
        ),
    )
    assert id_link.find_parent("th").find("small").get_text(strip=True) == "integer"


# 35-1-02e unit 04: the create and update views resolve by element key and read the element rows (D-008, D-009).


def _legacy_model(version, uuid_: str, name: str) -> Model:
    """A legacy `Model` with its `Metadata` row, as the writes of HEAD make it (the writes stay legacy until 35-1-10)."""
    dataset = version.dataset
    model = ModelFactory(dataset=dataset, metadata_version=version, element_uuid=uuid_)
    MetadataFactory(
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        dataset=dataset,
        uuid=uuid_,
        name=name,
        metadata_version=version,
    )
    return model


@pytest.mark.django_db
def test_model_update_form_shows_the_values_of_the_model_element_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person", title="Asmuo", description="Aprašymas", level_given=3)
    add_property(version, "p-1", "m-1", "id", access="public")

    resp = app.get(reverse("model-update", args=[version.dataset.pk, version.pk, "Person"]))

    form = resp.forms["model-form"]
    assert form["name"].value == "Person"
    assert form["title"].value == "Asmuo"
    assert form["description"].value == "Aprašymas"
    assert form["level"].value == "3"


@pytest.mark.django_db
def test_model_update_form_shows_the_model_of_the_version_given(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    add_model(draft, "m-1", "x/Person", title="Juodraštis")
    add_model(released, "m-1", "x/Person", title="Išleista")

    resp = app.get(reverse("model-update", args=[dataset.pk, draft.pk, "Person"]))

    assert resp.forms["model-form"]["title"].value == "Juodraštis"


@pytest.mark.django_db
def test_model_update_post_without_a_legacy_row_writes_the_element_only(app: DjangoTestApp):
    """A draft with no legacy row (a copy, D-044): the model element is written, and no legacy row is created."""
    app.set_user(UserFactory(is_staff=True))
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "id", access="public")
    form = app.get(reverse("model-update", args=[version.dataset.pk, version.pk, "Person"])).forms["model-form"]
    form["title"] = "Pakeistas"

    assert form.submit().status_code == 302
    assert (
        VersionElement.objects.get(version=version, uuid="m-1").current.safe_translation_getter(
            "title", any_language=True
        )
        == "Pakeistas"
    )
    assert not Metadata.objects.filter(
        metadata_version=version, content_type=ContentType.objects.get_for_model(Model)
    ).exists()


@pytest.mark.django_db
def test_model_create_lists_the_models_the_user_sees_by_element_access(rf):
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Open")
    add_property(version, "p-1", "m-1", "id", access="public")
    add_model(version, "m-2", "x/Closed")
    add_property(version, "p-2", "m-2", "id", access="private")
    request = rf.get("/")
    request.user = AnonymousUser()
    view = ModelCreateView()
    view.setup(request, pk=dataset.pk, version_id=version.pk)

    view.dispatch(request, pk=dataset.pk, version_id=version.pk)

    assert [model.name for model in view.models] == ["Open"]


@pytest.mark.django_db
def test_enum_create_form_is_built_from_the_element_rows(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person", title="Asmuo")
    add_property(version, "p-1", "m-1", "kind", access="public", type="string", title="Rūšis")

    resp = app.get(reverse("enum-create", args=[version.dataset.pk, version.pk, "Person", "kind"]))

    assert resp.context["parent_links"][_model_url_of(version, "Person")] == "Asmuo"
    assert resp.context["parent_links"][_property_url_of(version, "Person", "kind")] == "Rūšis"


@pytest.mark.django_db
def test_enum_create_resolves_the_property_in_the_version_given(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    add_model(draft, "m-1", "x/Person")
    add_property(draft, "p-1", "m-1", "kind", access="public", type="string", title="Juodraštis")
    add_model(released, "m-1", "x/Person")
    add_property(released, "p-1", "m-1", "kind", access="public", type="string", title="Išleista")

    resp = app.get(reverse("enum-create", args=[dataset.pk, draft.pk, "Person", "kind"]))

    assert resp.context["parent_links"][_property_url_of(draft, "Person", "kind")] == "Juodraštis"


def _model_url_of(version, name: str) -> str:
    return reverse("model-structure", args=[version.dataset.pk, version.pk, name])


def _property_url_of(version, model: str, prop: str) -> str:
    return reverse("property-structure", args=[version.dataset.pk, version.pk, model, prop])


@pytest.mark.django_db
def test_model_delete_removes_the_model_of_the_version_given(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    draft_model = _legacy_model(draft, "m-1", "x/Person")
    released_model = _legacy_model(released, "m-1", "x/Person")
    add_model(draft, "m-1", "x/Person")
    add_model(released, "m-1", "x/Person")

    app.post(reverse("model-delete", args=[dataset.pk, draft.pk, "Person"]))

    assert not Model.objects.filter(pk=draft_model.pk).exists()
    assert Model.objects.filter(pk=released_model.pk).exists()


@pytest.mark.django_db
def test_property_create_form_is_built_from_the_model_element_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person", title="Asmuo")
    add_property(version, "p-1", "m-1", "id", access="public")

    resp = app.get(reverse("property-create", args=[version.dataset.pk, version.pk, "Person"]))

    assert resp.forms["property-form"] is not None
    assert "Asmuo" in [crumb.title for crumb in resp.context["breadcrumbs"]]


@pytest.mark.django_db
def test_property_create_resolves_the_model_in_the_version_given(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    add_model(draft, "m-1", "x/Person", title="Juodraštis")
    add_model(released, "m-1", "x/Person", title="Išleista")

    resp = app.get(reverse("property-create", args=[dataset.pk, draft.pk, "Person"]))

    assert "Juodraštis" in [crumb.title for crumb in resp.context["breadcrumbs"]]


@pytest.mark.django_db
def test_property_update_form_shows_the_values_of_the_property_element_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "kind", access="public", type="string", title="Rūšis", level_given=3)

    resp = app.get(reverse("property-update", args=[version.dataset.pk, version.pk, "Person", "kind"]))

    form = resp.forms["property-form"]
    assert form["name"].value == "kind"
    assert form["type"].value == "string"
    assert form["title"].value == "Rūšis"
    assert form["level"].value == "3"


@pytest.mark.django_db
def test_property_update_form_shows_the_property_of_the_version_given(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    add_model(draft, "m-1", "x/Person")
    add_property(draft, "p-1", "m-1", "kind", access="public", type="string", title="Juodraštis")
    add_model(released, "m-1", "x/Person")
    add_property(released, "p-1", "m-1", "kind", access="public", type="integer", title="Išleista")

    resp = app.get(reverse("property-update", args=[dataset.pk, draft.pk, "Person", "kind"]))

    form = resp.forms["property-form"]
    assert form["title"].value == "Juodraštis"
    assert form["type"].value == "string"


@pytest.mark.django_db
def test_property_update_post_without_a_legacy_row_writes_the_element_only(app: DjangoTestApp):
    """A draft with no legacy row (a copy, D-044): the property element is written, and no legacy row is created."""
    app.set_user(UserFactory(is_staff=True))
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person")
    add_property(version, "p-1", "m-1", "kind", access="public", type="string")
    form = app.get(reverse("property-update", args=[version.dataset.pk, version.pk, "Person", "kind"])).forms[
        "property-form"
    ]
    form["title"] = "Pakeistas"

    assert form.submit().status_code == 302
    element = VersionElement.objects.get(version=version, uuid="p-1").current
    assert element.safe_translation_getter("title", any_language=True) == "Pakeistas"
    assert not Metadata.objects.filter(
        metadata_version=version, content_type=ContentType.objects.get_for_model(Property)
    ).exists()


@pytest.mark.django_db
def test_model_scope_create_form_is_built_from_the_model_element_row(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    add_model(version, "m-1", "x/Person", title="Asmuo")
    add_property(version, "p-1", "m-1", "id", access="public")

    resp = app.get(reverse("model-scope-create", args=[version.dataset.pk, version.pk, "Person"]))

    assert resp.forms["property-form"]["dataset_id"].value == str(version.dataset.pk)
    assert "model_id" not in resp.forms["property-form"].fields


@pytest.mark.django_db
def test_model_scope_create_writes_the_model_of_the_version_given(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    draft = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, version=1)
    draft_model = _legacy_model(draft, "m-1", "x/Person")
    released_model = _legacy_model(released, "m-1", "x/Person")
    add_model(draft, "m-1", "x/Person")
    add_model(released, "m-1", "x/Person")

    form = app.get(reverse("model-scope-create", args=[dataset.pk, draft.pk, "Person"])).forms["property-form"]
    form["ref"] = "test_scope"
    form["prepare"] = "open"
    resp = form.submit()

    assert resp.location.endswith(reverse("model-structure", args=[dataset.pk, draft.pk, "Person"]))
    assert draft_model.model_scopes.count() == 1
    assert released_model.model_scopes.count() == 0


@pytest.mark.django_db
def test_model_create_with_a_distribution_whose_name_the_draft_holds_shows_the_error(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()
    draft = get_or_create_root_draft(dataset)
    add_distribution_element(draft, "taken")
    distribution = DatasetDistributionFactory(dataset=dataset, name="taken")

    form = app.get(reverse("model-create", args=[dataset.pk, draft.pk])).forms["model-form"]
    form["name"] = "Clashing"
    form["distribution"].force_value(distribution.pk)
    response = form.submit()

    assert response.status_code == 200
    assert "distribution" in response.context["form"].errors
    assert not Model.objects.filter(metadata_version=draft).exists()
    assert not VersionElement.objects.filter(
        version=draft, element_type=ContentType.objects.get_for_model(ModelElement), current_id__isnull=False
    ).exists()


# `_legacy_object` finds the legacy row of a keyed kind by its element uuid only (D-065, D-072, D-076); no `Metadata` row.


@pytest.mark.django_db
def test_legacy_object_finds_a_model_property_enum_item_and_scope_by_their_element_key():
    version = VersionFactory(status=VersionStatus.DRAFT)
    model = ModelFactory(dataset=version.dataset, metadata_version=version, element_uuid="m-1")
    prop = PropertyFactory(model=model, metadata_version=version, element_uuid="p-1")
    item = EnumItemFactory(enum=EnumFactory(metadata_version=version), metadata_version=version, element_uuid="i-1")
    scope = ModelScopeFactory(model=model, metadata_version=version, element_uuid="s-1")

    assert _legacy_object(version, Model, "m-1") == model
    assert _legacy_object(version, Property, "p-1") == prop
    assert _legacy_object(version, EnumItem, "i-1") == item
    assert _legacy_object(version, ModelScope, "s-1") == scope


@pytest.mark.django_db
def test_legacy_object_does_not_read_a_metadata_row_of_the_element():
    version = VersionFactory(status=VersionStatus.DRAFT)
    model = ModelFactory(dataset=version.dataset, metadata_version=version)
    MetadataFactory(
        dataset=version.dataset,
        metadata_version=version,
        uuid="m-1",
        content_type=ContentType.objects.get_for_model(Model),
        object_id=model.pk,
    )

    assert _legacy_object(version, Model, "m-1") is None
