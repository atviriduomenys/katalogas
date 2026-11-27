from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone
from django_webtest import DjangoTestApp
from factory.django import FileField

from vitrina.api.factories import APIKeyFactory
from vitrina.classifiers.factories import ConceptFactory, FrequencyFactory
from vitrina.classifiers.models import ConceptSchema
from vitrina.cms.factories import FilerFileFactory
from vitrina.datasets.factories import DatasetFactory, DatasetStructureFactory, DCATResourceSubclassFactory
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.orgs.factories import OrganizationFactory, RepresentativeFactory
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Manifest, ManifestState, Version
from vitrina.structure.services import create_draft, create_structure_objects, latest_released_version
from vitrina.users.factories import UserFactory


def _released(dataset, major: int, minor: int, patch: int, **kwargs) -> Version:
    return VersionFactory(
        dataset=dataset,
        draft=False,
        status=VersionStatus.PRE_RELEASE,
        major=major,
        minor=minor,
        patch=patch,
        **kwargs,
    )


def _without_root_draft(dataset) -> None:
    Version.objects.filter(dataset=dataset, parent__isnull=True, draft=True).delete()


@pytest.mark.django_db
def test_default_parent_is_highest_released_not_latest_created():
    dataset = DatasetFactory()
    v2 = _released(dataset, 2, 0, 0)
    _released(dataset, 1, 9, 0)

    draft = create_draft(dataset)

    assert draft.parent == v2
    assert (draft.major, draft.minor, draft.patch) == (2, 0, 0)
    assert draft.draft
    assert draft.status == VersionStatus.DRAFT


@pytest.mark.django_db
def test_draft_is_never_default_parent():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = create_draft(dataset, parent=released)

    assert latest_released_version(dataset) == released
    assert create_draft(dataset) == draft
    assert create_draft(dataset).parent == released


@pytest.mark.django_db
def test_second_call_on_same_parent_returns_existing_draft():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)

    first = create_draft(dataset)
    second = create_draft(dataset, parent=released)

    assert first == second
    assert Version.objects.filter(parent=released, draft=True).count() == 1


@pytest.mark.django_db
def test_drafts_on_different_parents_coexist():
    dataset = DatasetFactory()
    v1 = _released(dataset, 1, 0, 0)
    v2 = _released(dataset, 2, 0, 0)

    d1 = create_draft(dataset, parent=v1)
    d2 = create_draft(dataset, parent=v2)

    assert d1 != d2
    assert (d1.parent, d2.parent) == (v1, v2)
    assert (d1.major, d1.minor, d1.patch) == (1, 0, 0)
    assert (d2.major, d2.minor, d2.patch) == (2, 0, 0)


@pytest.mark.django_db
def test_no_released_version_uses_root_draft():
    dataset = DatasetFactory()
    root = dataset.dataset_version.get()

    draft = create_draft(dataset)

    assert draft == root
    assert draft.parent is None
    assert (draft.major, draft.minor, draft.patch) == (0, 0, 0)


@pytest.mark.django_db
def test_root_draft_is_created_when_missing():
    dataset = DatasetFactory()
    _without_root_draft(dataset)

    draft = create_draft(dataset)

    assert draft.parent is None
    assert draft.draft
    assert (draft.major, draft.minor, draft.patch) == (0, 0, 0)
    assert draft.dataset == dataset


@pytest.mark.django_db
def test_explicit_parent_must_be_released():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    draft = create_draft(dataset, parent=released)

    with pytest.raises(ValueError):
        create_draft(dataset, parent=draft)


@pytest.mark.django_db
def test_explicit_parent_must_belong_to_resource():
    released = _released(DatasetFactory(), 1, 0, 0)

    with pytest.raises(ValueError):
        create_draft(DatasetFactory(), parent=released)


@pytest.mark.django_db
def test_draft_copies_parent_base_pin():
    information_system = DatasetFactory()
    base = _released(information_system, 1, 0, 0)
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0, base=base)
    _without_root_draft(dataset)

    draft = create_draft(dataset)

    assert draft.parent == released
    assert draft.base == base


@pytest.mark.django_db
def test_draft_copies_parent_manifest_with_stale_false():
    dataset = DatasetFactory()
    released = _released(dataset, 1, 0, 0)
    built_at = timezone.now()
    Manifest.objects.create(
        version=released,
        document={"dataset": "copied"},
        spinta_version="2.2.0",
        stale=False,
        state=ManifestState.DONE,
        built_at=built_at,
    )

    draft = create_draft(dataset)
    manifest = Manifest.objects.get(version=draft)

    assert manifest.document == {"dataset": "copied"}
    assert manifest.spinta_version == "2.2.0"
    assert manifest.built_at == built_at
    assert manifest.stale is False
    assert manifest.state == ManifestState.DONE


@pytest.mark.django_db
def test_draft_has_no_manifest_when_parent_has_none():
    dataset = DatasetFactory()
    _released(dataset, 1, 0, 0)

    draft = create_draft(dataset)

    assert not Manifest.objects.filter(version=draft).exists()


@pytest.mark.django_db
def test_latest_version_orders_by_number_not_by_creation():
    dataset = DatasetFactory()
    v2 = _released(dataset, 2, 0, 0)
    _released(dataset, 1, 9, 0)

    assert dataset.latest_version() == v2


@pytest.mark.django_db
def test_import_without_version_calls_create_draft():
    manifest = (
        "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
        "1,datasets/gov/ivpk/adp,,,,,,,,,,,,,,,,,\n"
        "4,,,,Licence,,,,,,,,,,,,,,\n"
        "5,,,,,id,integer,,,,,,,,,,,,\n"
    )
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=manifest)),
        dataset=DatasetFactory(title="Title", description="Description", metadata="datasets/gov/ivpk/adp"),
    )
    structure.dataset.current_structure = structure
    structure.dataset.save()

    with patch("vitrina.structure.services.create_draft", wraps=create_draft) as spy:
        version = create_structure_objects(structure)

    spy.assert_called_once_with(structure.dataset)
    assert version.draft


@pytest.mark.django_db
def test_model_create_calls_create_draft(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    dataset = DatasetFactory()

    form = app.get(reverse("model-create-no-version", args=[dataset.pk])).forms["model-form"]
    form["name"] = "Model"
    with patch("vitrina.structure.views.create_draft", wraps=create_draft) as spy:
        form.submit()

    spy.assert_called_once_with(dataset)


@pytest.mark.django_db
def test_dataset_add_calls_create_draft(app: DjangoTestApp):
    FrequencyFactory(is_default=True)
    subclass = DCATResourceSubclassFactory()
    organization = OrganizationFactory()
    app.set_user(UserFactory(is_staff=True))

    url = reverse("dataset-add", kwargs={"pk": organization.id, "subclass_uuid": subclass.pk})
    form = app.get(url).forms["dataset-form"]
    form["title"] = "Create draft title"
    form["description"] = "Create draft description"
    form["access_rights"] = Dataset.PUBLIC
    with patch("vitrina.datasets.views.create_draft", wraps=create_draft) as spy:
        form.submit()

    spy.assert_called_once()
    assert spy.call_args.args[0].translations.filter(title="Create draft title").exists()


@pytest.mark.django_db
def test_dcat_dataset_create_calls_create_draft(app: DjangoTestApp):
    org = OrganizationFactory()
    subclass = DCATResourceSubclassFactory(name=DCATResourceSubclass.INFORMATION_SYSTEM)
    importance_schema = ConceptSchema.objects.get(uri=Dataset.INFORMATION_SYSTEM_IMPORTANCE_SCHEMA_URI)
    importance = ConceptFactory(concept_schemas=[importance_schema])
    is_type_schema = ConceptSchema.objects.get(uri=Dataset.INFORMATION_SYSTEM_TYPE_SCHEMA_URI)
    is_type = ConceptFactory(concept_schemas=[is_type_schema])
    FrequencyFactory(title="Nežinomas")
    app.set_user(UserFactory(is_staff=True))

    url = reverse("dcat-dataset-create", kwargs={"organization_id": org.pk, "subclass_uuid": subclass.pk})
    form = app.get(url).forms["wizard-fragment-form"]
    form["title"] = "Dcat draft"
    form["description"] = "Dcat draft description"
    form["name"] = "dcatdraft"
    form["identifier"] = "1234"
    form["information_system_importance"] = importance.pk
    form["information_system_type"] = is_type.pk
    form["information_system_publishers"] = [str(org.pk)]
    form["creator"].force_value(str(org.pk))
    form["information_system_assessment_url"] = "https://example.com/assessment"
    with patch("vitrina.dcat.views.dataset_views.create_draft", wraps=create_draft) as spy:
        form.submit()

    spy.assert_called_once()
    assert spy.call_args.args[0].translations.filter(title="Dcat draft").exists()


@pytest.mark.django_db
def test_api_create_dataset_calls_create_draft(app: DjangoTestApp):
    organization = OrganizationFactory()
    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
    )
    APIKeyFactory(representative=representative)
    app.extra_environ.update({"HTTP_AUTHORIZATION": "ApiKey test"})

    with patch("vitrina.api.serializers.create_draft", wraps=create_draft) as spy:
        app.post(reverse("api-dataset"), {"title": "API draft", "description": "API draft"})

    spy.assert_called_once()
    assert spy.call_args.args[0].translations.filter(title="API draft").exists()
