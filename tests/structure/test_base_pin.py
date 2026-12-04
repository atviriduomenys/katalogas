import pytest

from vitrina.datasets.factories import DatasetFactory, DCATResourceSubclassFactory
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Version
from vitrina.structure.services import (
    FrozenVersionError,
    create_draft,
    default_base,
    information_system_above,
    pin_base,
)


def _released(dataset, major: int, minor: int = 0, patch: int = 0) -> Version:
    return VersionFactory(
        dataset=dataset,
        draft=False,
        status=VersionStatus.PRE_RELEASE,
        major=major,
        minor=minor,
        patch=patch,
    )


def _information_system(**kwargs) -> Dataset:
    return DatasetFactory(subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.INFORMATION_SYSTEM), **kwargs)


def _child(parent: Dataset, name: str = DCATResourceSubclass.DATASET) -> Dataset:
    """A dataset moved under `parent` in the MP_Node tree, reloaded so its path is current.

    DatasetFactory makes a root draft before the move, with no base. It is dropped, so that the tests
    call create_draft on a dataset that is already placed in the tree, as the views do.
    """
    child = DatasetFactory(subclass=DCATResourceSubclassFactory(name=name))
    # Root insertions shift the paths of other roots, so the parent is reloaded before the move.
    child.move(Dataset.objects.get(pk=parent.pk), "sorted-child")
    Version.objects.filter(dataset=child.pk, parent__isnull=True, draft=True).delete()
    return Dataset.objects.get(pk=child.pk)


def _service(parent: Dataset) -> Dataset:
    return _child(parent, DCATResourceSubclass.SERVICE)


@pytest.mark.django_db
def test_dataset_under_information_system_defaults_to_latest_released_version():
    information_system = _information_system()
    _released(information_system, 1, 0, 0)
    latest = _released(information_system, 2, 0, 0)
    _released(information_system, 1, 9, 0)
    dataset = _child(information_system)

    draft = create_draft(dataset)

    assert draft.base == latest


@pytest.mark.django_db
def test_drafts_are_not_a_default_base():
    information_system = _information_system()
    released = _released(information_system, 1, 0, 0)
    VersionFactory(dataset=information_system, draft=True, parent=released, major=1, minor=0, patch=0)
    dataset = _child(information_system)

    assert default_base(dataset) == released


@pytest.mark.django_db
def test_information_system_without_release_defaults_to_its_open_draft():
    information_system = _information_system()
    dataset = _child(information_system)
    information_draft = Version.objects.get(dataset=information_system, draft=True)

    draft = create_draft(dataset)

    assert draft.base == information_draft


@pytest.mark.django_db
def test_dataset_under_uapi_service_takes_information_system_above_service():
    information_system = _information_system()
    latest = _released(information_system, 1, 0, 0)
    service = _service(information_system)
    _released(service, 1, 0, 0)
    dataset = _child(service)

    draft = create_draft(dataset)

    assert information_system_above(dataset) == information_system
    assert draft.base == latest


@pytest.mark.django_db
def test_nearest_information_system_wins():
    outer = _information_system()
    _released(outer, 1, 0, 0)
    inner = _information_system()
    inner.move(Dataset.objects.get(pk=outer.pk), "sorted-child")
    inner = Dataset.objects.get(pk=inner.pk)
    inner_latest = _released(inner, 3, 0, 0)
    dataset = _child(inner)

    assert information_system_above(dataset) == inner
    assert default_base(dataset) == inner_latest


@pytest.mark.django_db
def test_uapi_service_takes_no_base_even_under_information_system():
    information_system = _information_system()
    _released(information_system, 1, 0, 0)
    service = _service(information_system)

    draft = create_draft(service)

    assert information_system_above(service) is None
    assert draft.base is None


@pytest.mark.django_db
def test_series_under_information_system_takes_base():
    information_system = _information_system()
    latest = _released(information_system, 1, 0, 0)
    series = _child(information_system, DCATResourceSubclass.SERIES)

    assert create_draft(series).base == latest


@pytest.mark.django_db
def test_dataset_with_no_information_system_above_has_no_base():
    dataset = DatasetFactory()

    draft = create_draft(dataset)

    assert information_system_above(dataset) is None
    assert draft.base is None


@pytest.mark.django_db
def test_changing_base_on_draft_works():
    information_system = _information_system()
    first = _released(information_system, 1, 0, 0)
    _released(information_system, 2, 0, 0)
    dataset = _child(information_system)
    draft = create_draft(dataset, parent=_released(dataset, 1, 0, 0))

    pin_base(draft, first)

    draft.refresh_from_db()
    assert draft.base == first


@pytest.mark.django_db
def test_base_on_draft_may_be_cleared():
    information_system = _information_system()
    latest = _released(information_system, 1, 0, 0)
    dataset = _child(information_system)
    draft = create_draft(dataset)
    assert draft.base == latest

    pin_base(draft, None)

    draft.refresh_from_db()
    assert draft.base is None


@pytest.mark.django_db
def test_draft_may_pin_draft_of_information_system():
    information_system = _information_system()
    _released(information_system, 1, 0, 0)
    information_system_draft = create_draft(information_system)
    dataset = _child(information_system)
    draft = create_draft(dataset)

    pin_base(draft, information_system_draft)

    draft.refresh_from_db()
    assert draft.base == information_system_draft


@pytest.mark.django_db
def test_base_must_be_version_of_information_system_above():
    information_system = _information_system()
    other = _information_system()
    other_version = _released(other, 1, 0, 0)
    dataset = _child(information_system)
    draft = create_draft(dataset)

    with pytest.raises(ValueError):
        pin_base(draft, other_version)


@pytest.mark.django_db
def test_base_is_rejected_without_information_system_above():
    information_system = _information_system()
    version = _released(information_system, 1, 0, 0)
    draft = create_draft(DatasetFactory())

    with pytest.raises(ValueError):
        pin_base(draft, version)


@pytest.mark.django_db
def test_uapi_service_base_is_rejected():
    information_system = _information_system()
    version = _released(information_system, 1, 0, 0)
    service = _service(information_system)
    draft = create_draft(service)

    with pytest.raises(ValueError):
        pin_base(draft, version)


@pytest.mark.django_db
def test_released_version_base_cannot_change():
    information_system = _information_system()
    first = _released(information_system, 1, 0, 0)
    latest = _released(information_system, 2, 0, 0)
    dataset = _child(information_system)
    released = _released(dataset, 1, 0, 0)
    released.base = first
    released.save(update_fields=["base"])

    with pytest.raises(FrozenVersionError):
        pin_base(released, latest)

    released.refresh_from_db()
    assert released.base == first
