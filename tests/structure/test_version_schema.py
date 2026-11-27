import pytest
from django.db import IntegrityError, transaction

from vitrina.datasets.factories import DatasetFactory
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory
from vitrina.structure.models import Version
from vitrina.structure.services import FrozenVersionError, _ensure_draft
from vitrina.structure.semver import InvalidVersionNumber, VersionNumber, parse_version_number


@pytest.mark.parametrize("text", ["1.2.3", "0.0.0", "10.20.30"])
def test_parse_version_number_accepts_three_integers(text):
    assert parse_version_number(text) == VersionNumber(*map(int, text.split(".")))


@pytest.mark.parametrize(
    "text",
    [
        "1.2",
        "1",
        "1.2.3.4",
        "1.2.3-rc1",
        "1.2.3+b1",
        "a.b.c",
        "01.2.3",
        "1.02.3",
        "1.2.03",
        "1.2.-3",
        "+1.2.3",
        " 1.2.3",
        "1.2.3 ",
        "1.2.3\n",
        "1..3",
        "",
        "١.٢.٣",
        "1.2.2147483648",
    ],
)
def test_parse_version_number_rejects_other_text(text):
    with pytest.raises(InvalidVersionNumber):
        parse_version_number(text)


@pytest.mark.django_db
def test_second_released_number_is_rejected():
    dataset = DatasetFactory()
    VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)

    with pytest.raises(IntegrityError), transaction.atomic():
        VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)


@pytest.mark.django_db
def test_same_released_number_on_other_dataset_is_allowed():
    VersionFactory(draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    VersionFactory(draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)

    assert Version.objects.filter(major=1, minor=0, patch=0).count() == 2


@pytest.mark.django_db
def test_second_open_draft_on_same_parent_is_rejected():
    dataset = DatasetFactory()
    parent = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    VersionFactory(dataset=dataset, parent=parent, draft=True, major=1, minor=0, patch=0)

    with pytest.raises(IntegrityError), transaction.atomic():
        VersionFactory(dataset=dataset, parent=parent, draft=True, major=1, minor=0, patch=0)


@pytest.mark.django_db
def test_drafts_on_different_parents_are_allowed():
    dataset = DatasetFactory()
    v1 = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    v2 = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=2, minor=0, patch=0)
    VersionFactory(dataset=dataset, parent=v1, draft=True, major=1, minor=0, patch=0)
    VersionFactory(dataset=dataset, parent=v2, draft=True, major=2, minor=0, patch=0)

    assert Version.objects.filter(parent__in=[v1, v2], draft=True).count() == 2


@pytest.mark.django_db
def test_second_root_draft_is_rejected():
    # DatasetFactory already creates the root draft (its metadata hook).
    dataset = DatasetFactory()
    root = dataset.dataset_version.get()
    assert root.draft and root.parent is None

    with pytest.raises(IntegrityError), transaction.atomic():
        Version.objects.create(dataset=dataset, parent=None, draft=True, status=VersionStatus.DRAFT, version=2)


@pytest.mark.django_db
def test_root_draft_and_child_draft_are_allowed():
    dataset = DatasetFactory()
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    VersionFactory(dataset=dataset, parent=released, draft=True)

    assert Version.objects.filter(dataset=dataset, draft=True).count() == 2


@pytest.mark.django_db
def test_label_shows_draft_marker():
    dataset = DatasetFactory()
    released = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=2, patch=3)
    draft = VersionFactory(dataset=dataset, parent=released, draft=True, major=1, minor=2, patch=3)
    root = DatasetFactory().dataset_version.get()

    assert released.label == "1.2.3"
    assert draft.label == "1.2.3 (Juodraštis)"
    assert (root.major, root.minor, root.patch) == (0, 0, 0)
    assert root.label == "0.0.0 (Juodraštis)"


@pytest.mark.django_db
def test_sort_key_orders_by_number_then_id():
    dataset = DatasetFactory()
    v_2_0_0 = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=2, minor=0, patch=0)
    v_1_10_0 = VersionFactory(
        dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=10, patch=0
    )
    v_1_2_3 = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=2, patch=3)

    ordered = sorted([v_2_0_0, v_1_10_0, v_1_2_3], key=lambda v: v.sort_key)

    assert ordered == [v_1_2_3, v_1_10_0, v_2_0_0]
    assert v_2_0_0.sort_key == (2, 0, 0, v_2_0_0.pk)


@pytest.mark.django_db
def test_frozen_guard_follows_draft_flag():
    version = VersionFactory(status=VersionStatus.DRAFT, draft=False)

    with pytest.raises(FrozenVersionError):
        _ensure_draft(version)


@pytest.mark.django_db
def test_draft_flag_allows_writes_to_draft():
    released = VersionFactory(draft=False, status=VersionStatus.PRE_RELEASE, major=1, minor=0, patch=0)
    draft = VersionFactory(dataset=released.dataset, parent=released, status=VersionStatus.DRAFT, draft=True)

    _ensure_draft(draft)
