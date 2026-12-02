import uuid

import pytest
from django.contrib.contenttypes.models import ContentType

from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import VersionStatus
from tests.structure.helpers import legacy_metadata_row
from vitrina.structure.factories import ModelFactory, VersionFactory
from vitrina.structure.models import Metadata, Model, ModelElement, Version, VersionElement
from vitrina.structure.services import create_draft, resolve_base_model

ANIMAL = "datasets/gov/base/example/Animal"


def _released(dataset, major: int, minor: int = 0, patch: int = 0) -> Version:
    return VersionFactory(
        dataset=dataset,
        draft=False,
        status=VersionStatus.PRE_RELEASE,
        major=major,
        minor=minor,
        patch=patch,
    )


def _model(version: Version, name: str = ANIMAL) -> VersionElement:
    """The model row of `version`, as the import writes it: a `ModelElement` and its `VersionElement` (spec 6.2)."""
    element = ModelElement.objects.create(name=name)
    return VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(ModelElement),
        uuid=str(uuid.uuid4()),
        name=name,
        current_id=element.pk,
        origin=version,
    )


@pytest.mark.django_db
def test_resolves_model_of_released_version_not_draft():
    base_dataset = DatasetFactory()
    released = _released(base_dataset, 1)
    released_model = _model(released)
    _model(create_draft(base_dataset, parent=released))
    importing = create_draft(DatasetFactory())

    resolved = resolve_base_model(ANIMAL, importing)

    assert resolved == released_model
    assert resolved.version == released


@pytest.mark.django_db
def test_draft_only_model_does_not_resolve():
    base_dataset = DatasetFactory()
    _model(create_draft(base_dataset))
    importing = create_draft(DatasetFactory())

    assert resolve_base_model(ANIMAL, importing) is None


@pytest.mark.django_db
def test_stable_status_is_not_a_release():
    base_dataset = DatasetFactory()
    released = _released(base_dataset, 1)
    _model(released, name="datasets/gov/base/example/Other")
    stable_draft = create_draft(base_dataset, parent=released)
    _model(stable_draft)
    stable_draft.status = VersionStatus.STABLE
    stable_draft.save()
    importing = create_draft(DatasetFactory())

    assert resolve_base_model(ANIMAL, importing) is None


@pytest.mark.django_db
def test_model_missing_from_latest_release_does_not_resolve():
    base_dataset = DatasetFactory()
    old = _released(base_dataset, 1)
    _model(old)
    _released(base_dataset, 2)
    importing = create_draft(DatasetFactory())

    assert resolve_base_model(ANIMAL, importing) is None


@pytest.mark.django_db
def test_highest_released_version_with_the_model_is_used():
    base_dataset = DatasetFactory()
    _model(_released(base_dataset, 1, 9, 0))
    newest = _released(base_dataset, 2)
    newest_model = _model(newest)
    importing = create_draft(DatasetFactory())

    assert resolve_base_model(ANIMAL, importing) == newest_model


@pytest.mark.django_db
def test_model_of_the_importing_version_resolves_first():
    base_dataset = DatasetFactory()
    _model(_released(base_dataset, 1))
    importing = create_draft(base_dataset)
    same_file_model = _model(importing)

    assert resolve_base_model(ANIMAL, importing) == same_file_model


@pytest.mark.django_db
def test_unknown_model_does_not_resolve():
    _released(DatasetFactory(), 1)
    importing = create_draft(DatasetFactory())

    assert resolve_base_model("datasets/gov/none/Missing", importing) is None


@pytest.mark.django_db
def test_released_model_resolves_after_its_metadata_rows_are_gone():
    """The lookup reads the element rows by name, not `Metadata` (spec 5.8, D-022)."""
    base_dataset = DatasetFactory()
    released = _released(base_dataset, 1)
    released_model = _model(released)
    legacy = ModelFactory(dataset=base_dataset, metadata_version=released)
    legacy_metadata_row(
        content_type=ContentType.objects.get_for_model(Model),
        object_id=legacy.pk,
        dataset=base_dataset,
        name=ANIMAL,
        metadata_version=released,
    )
    Metadata.objects.filter(metadata_version=released).delete()
    importing = create_draft(DatasetFactory())

    assert resolve_base_model(ANIMAL, importing) == released_model
