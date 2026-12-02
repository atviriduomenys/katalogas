from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType

from vitrina.structure.factories import UMLDiagramFactory, ModelFactory, VersionFactory
from vitrina.structure import UMLDiagramStatus, VersionStatus
from vitrina.structure.models import (
    Manifest,
    ManifestState,
    Metadata,
    Model,
    ModelElement,
    PropertyElement,
    VersionElement,
)


def test_uml_diagram_outdated_if_model_saved():
    uml_diagram = UMLDiagramFactory(status=UMLDiagramStatus.UP_TO_DATE)
    version = uml_diagram.metadata_version

    assert uml_diagram.version_counter == 0
    assert uml_diagram.status == UMLDiagramStatus.UP_TO_DATE

    ModelFactory(metadata_version=version)

    uml_diagram.refresh_from_db()
    assert uml_diagram.version_counter == 1
    assert uml_diagram.status == UMLDiagramStatus.OUTDATED


def test_uml_diagram_outdated_if_model_deleted():
    model = ModelFactory()
    version = model.metadata_version
    uml_diagram = UMLDiagramFactory(metadata_version=version, status=UMLDiagramStatus.UP_TO_DATE)

    assert uml_diagram.status == UMLDiagramStatus.UP_TO_DATE
    assert uml_diagram.version_counter == 0
    model.delete()

    uml_diagram.refresh_from_db()
    assert uml_diagram.version_counter == 1
    assert uml_diagram.status == UMLDiagramStatus.OUTDATED


# Element rows (spec 6.5): an element belongs to the versions that hold it in VersionElement.


def _link(version, element, uuid: str) -> VersionElement:
    """The version row of `element`, as the writers make it."""
    return VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(type(element)),
        uuid=uuid,
        name=element.name,
        current_id=element.pk,
        origin=version,
    )


def _settle(version) -> None:
    """A Manifest that is done and not stale, made after the setup rows so that their saves do not count."""
    Manifest.objects.update_or_create(version=version, defaults={"stale": False, "state": ManifestState.DONE})


def _model(version) -> ModelElement:
    model = ModelElement.objects.create(uuid="m-1", name="datasets/x/Person")
    _link(version, model, "m-1")
    return model


def _property(version) -> PropertyElement:
    prop = PropertyElement.objects.create(uuid="p-1", name="id", model_uuid="m-1")
    _link(version, prop, "p-1")
    return prop


def _version_element(version) -> VersionElement:
    return VersionElement.objects.get(version=version, uuid=_model(version).uuid)


def _stale(version) -> bool:
    return Manifest.objects.get(version=version).stale


@pytest.mark.django_db
@pytest.mark.parametrize("make", [_model, _property, _version_element])
def test_save_of_an_element_row_of_a_draft_marks_stale_and_schedules_the_job(make):
    version = VersionFactory(status=VersionStatus.DRAFT)
    row = make(version)
    _settle(version)

    with patch("vitrina.structure.signals.schedule_manifest_job") as schedule:
        row.save()

    assert _stale(version) is True
    schedule.assert_called_with(version.pk)


@pytest.mark.django_db
@pytest.mark.parametrize("make", [_model, _property, _version_element])
def test_delete_of_an_element_row_of_a_draft_marks_stale_and_schedules_the_job(make):
    version = VersionFactory(status=VersionStatus.DRAFT)
    row = make(version)
    _settle(version)

    with patch("vitrina.structure.signals.schedule_manifest_job") as schedule:
        row.delete()

    assert _stale(version) is True
    schedule.assert_called_with(version.pk)


@pytest.mark.django_db
def test_save_of_an_element_of_a_released_version_leaves_the_draft_manifest():
    draft = VersionFactory(status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=draft.dataset, status=VersionStatus.STABLE)
    row = _model(released)
    _settle(draft)

    row.save()

    assert _stale(draft) is False


@pytest.mark.django_db
def test_save_of_an_element_shared_with_a_draft_marks_the_draft_stale():
    draft = VersionFactory(status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=draft.dataset, status=VersionStatus.STABLE)
    model = ModelElement.objects.create(uuid="m-1", name="datasets/x/Person")
    _link(released, model, "m-1")
    _link(draft, model, "m-1")
    _settle(draft)
    _settle(released)

    model.save()

    assert _stale(draft) is True
    assert _stale(released) is False


@pytest.mark.django_db
def test_save_of_an_element_outdates_the_uml_diagram_of_its_draft():
    version = VersionFactory(status=VersionStatus.DRAFT)
    row = _model(version)
    uml_diagram = UMLDiagramFactory(metadata_version=version, status=UMLDiagramStatus.UP_TO_DATE)

    row.save()

    uml_diagram.refresh_from_db()
    assert uml_diagram.version_counter == 1
    assert uml_diagram.status == UMLDiagramStatus.OUTDATED


@pytest.mark.django_db
def test_save_of_an_element_row_writes_no_metadata_row():
    version = VersionFactory(status=VersionStatus.DRAFT)
    model = _model(version)
    prop = _property(version)
    before = Metadata.objects.filter(metadata_version=version).count()

    model.save()
    prop.save()

    assert Metadata.objects.filter(metadata_version=version).count() == before


@pytest.mark.django_db
def test_save_of_a_metadata_row_does_not_mark_the_draft_manifest_stale_or_outdate_the_uml_diagram():
    version = VersionFactory(status=VersionStatus.DRAFT)
    _settle(version)
    uml_diagram = UMLDiagramFactory(metadata_version=version, status=UMLDiagramStatus.UP_TO_DATE)

    Metadata.objects.create(
        dataset=version.dataset,
        metadata_version=version,
        uuid="m-1",
        name="Person",
        content_type=ContentType.objects.get_for_model(Model),
        object_id=0,
        version=1,
    )

    uml_diagram.refresh_from_db()
    assert _stale(version) is False
    assert uml_diagram.status == UMLDiagramStatus.UP_TO_DATE


@pytest.mark.django_db
def test_save_of_an_element_a_draft_replaced_marks_the_draft_stale():
    draft = VersionFactory(status=VersionStatus.DRAFT)
    released = VersionFactory(dataset=draft.dataset, status=VersionStatus.STABLE)
    model = ModelElement.objects.create(uuid="m-1", name="datasets/x/Person")
    _link(released, model, "m-1")
    VersionElement.objects.create(
        version=draft,
        element_type=ContentType.objects.get_for_model(model),
        uuid="m-1",
        name=model.name,
        previous_id=model.pk,
        origin=released,
    )
    _settle(draft)

    model.save()

    assert _stale(draft) is True
