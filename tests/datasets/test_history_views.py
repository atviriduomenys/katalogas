import pytest
import reversion
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_webtest import DjangoTestApp
from reversion.models import Version

from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset
from vitrina.history import FieldChange
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.models import DatasetDistribution
from vitrina.structure.factories import MetadataFactory, ModelFactory, PropertyFactory
from vitrina.structure.models import Metadata, Model, Property
from vitrina.orgs.factories import OrganizationFactory, RepresentativeFactory
from vitrina.orgs.models import Representative
from vitrina.users.factories import UserFactory

pytestmark = pytest.mark.django_db


def label(model, field_name: str) -> str:
    return str(model._meta.get_field(field_name).verbose_name)


def save_in_revision(*objects) -> None:
    with reversion.create_revision():
        for obj in objects:
            obj.save()


def history(app: DjangoTestApp, dataset: Dataset) -> list[dict]:
    return app.get(reverse("dataset-history", args=[dataset.pk])).context["history"]


def objects_of(entry: dict) -> list[tuple]:
    return entry["action"]["objects"]


def add_metadata(obj, dataset: Dataset, **kwargs) -> Metadata:
    return MetadataFactory(
        content_type=ContentType.objects.get_for_model(obj),
        object_id=obj.pk,
        dataset=dataset,
        metadata_version=None,
        access=Metadata.OPEN,
        **kwargs,
    )


def make_property(dataset: Dataset, model: Model | None = None, model_name: str = "") -> tuple[Property, Metadata]:
    if model is None:
        model = ModelFactory(dataset=dataset, metadata_version=None)
        add_metadata(model, dataset, name=model_name)
    prop = PropertyFactory(model=model, metadata_version=None, given=True)
    return prop, add_metadata(prop, dataset, name="title", level=3)


@pytest.fixture
def organization():
    return OrganizationFactory()


@pytest.fixture
def maintainer(organization):
    representative = RepresentativeFactory(
        content_type=ContentType.objects.get_for_model(organization),
        object_id=organization.pk,
        role=Representative.OPEN_DATA_COORDINATOR,
    )
    return representative.user


@pytest.fixture
def dataset(organization):
    dataset = DatasetFactory(organization=organization, landing_page="https://old.lt")
    save_in_revision(dataset)
    dataset.landing_page = "https://new.lt"
    save_in_revision(dataset)
    return dataset


def test_dataset_history_maintainer_sees_changes(app: DjangoTestApp, maintainer, dataset):
    app.set_user(maintainer)

    _, _, diff = objects_of(history(app, dataset)[0])[0]

    assert FieldChange(label(Dataset, "landing_page"), "https://old.lt", "https://new.lt") in diff.changes


def test_dataset_history_anonymous_sees_no_changes(app: DjangoTestApp, dataset):
    entries = history(app, dataset)

    assert entries
    assert all(diff is None for entry in entries for _, _, diff in objects_of(entry))


def test_dataset_history_other_user_sees_no_changes(app: DjangoTestApp, dataset):
    app.set_user(UserFactory())

    entries = history(app, dataset)

    assert entries
    assert all(diff is None for entry in entries for _, _, diff in objects_of(entry))


def test_dataset_history_title_change_shows_under_dataset(app: DjangoTestApp, maintainer, dataset):
    translation = dataset.translations.get(language_code="lt")
    old_title = translation.title
    save_in_revision(translation)
    translation.title = "New title"
    save_in_revision(translation)
    app.set_user(maintainer)

    objects = objects_of(history(app, dataset)[0])

    assert len(objects) == 1
    repr_, _, diff = objects[0]
    assert repr_ == str(Dataset.objects.get(pk=dataset.pk))
    title_label = label(Dataset._parler_meta.root_model, "title")
    assert FieldChange(f"{title_label} (lt)", old_title, "New title") in diff.changes


def test_dataset_history_metadata_change_shows_under_property(app: DjangoTestApp, maintainer, dataset):
    prop, metadata = make_property(dataset)
    save_in_revision(prop, metadata)
    metadata.level = 4
    save_in_revision(prop, metadata)
    app.set_user(maintainer)

    objects = objects_of(history(app, dataset)[0])

    assert len(objects) == 1
    repr_, _, diff = objects[0]
    assert repr_ == str(Property.objects.get(pk=prop.pk))
    assert FieldChange(label(Metadata, "level"), "3", "4") in diff.changes


def test_dataset_history_large_revision_is_collapsed(app: DjangoTestApp, maintainer, dataset):
    first, first_metadata = make_property(dataset)
    properties = [first, first_metadata]
    for _ in range(20):
        properties.extend(make_property(dataset, model=first.model))
    save_in_revision(*properties)
    app.set_user(maintainer)

    entry = history(app, dataset)[0]

    assert entry["action"]["collapsed"] == ["Savybės (21)"]
    assert objects_of(entry) == []


def test_dataset_history_query_count_does_not_grow(app: DjangoTestApp, maintainer, dataset):
    def extra_queries_for_maintainer() -> int:
        url = reverse("dataset-history", args=[dataset.pk])
        app.set_user(maintainer)
        app.get(url)
        with CaptureQueriesContext(connection) as maintainer_queries:
            app.get(url)
        app.set_user(None)
        app.get(url)
        with CaptureQueriesContext(connection) as anonymous_queries:
            app.get(url)
        return len(maintainer_queries) - len(anonymous_queries)

    small = extra_queries_for_maintainer()
    for index in range(4):
        dataset.landing_page = f"https://new{index}.lt"
        save_in_revision(dataset)
    large = extra_queries_for_maintainer()

    assert large == small


def test_dataset_history_distribution_title_change_shows_under_distribution(app: DjangoTestApp, maintainer, dataset):
    distribution = DatasetDistributionFactory(dataset=dataset)
    translation = distribution.translations.get(language_code="lt")
    old_title = translation.title
    save_in_revision(distribution, translation)
    translation.title = "New distribution title"
    save_in_revision(translation)
    app.set_user(maintainer)

    objects = objects_of(history(app, dataset)[0])

    assert len(objects) == 1
    _, _, diff = objects[0]
    title_label = label(DatasetDistribution._parler_meta.root_model, "title")
    assert FieldChange(f"{title_label} (lt)", old_title, "New distribution title") in diff.changes


def test_dataset_history_skips_distribution_version_without_data(app: DjangoTestApp, dataset):
    distribution = DatasetDistributionFactory(dataset=dataset)
    save_in_revision(distribution)
    Version.objects.get_for_object(distribution).update(serialized_data="")

    resp = app.get(reverse("dataset-history", args=[dataset.pk]))

    assert resp.status_code == 200


def test_dataset_history_long_description_shows_word_diff(app: DjangoTestApp, maintainer, dataset):
    translation = dataset.translations.get(language_code="lt")
    translation.description = "Senas aprašymas. " * 20 + "Pabaiga sena."
    save_in_revision(translation)
    translation.description = "Senas aprašymas. " * 20 + "Pabaiga nauja."
    save_in_revision(translation)
    app.set_user(maintainer)

    resp = app.get(reverse("dataset-history", args=[dataset.pk]))

    assert "<del>sena.</del>" in resp.text
    assert "<ins>nauja.</ins>" in resp.text


def changes_in(entries: list[dict]) -> list[FieldChange]:
    return [change for entry in entries for _, _, diff in objects_of(entry) if diff for change in diff.changes]


def test_dataset_history_metadata_change_on_named_unversioned_property(app: DjangoTestApp, maintainer, dataset):
    prop, metadata = make_property(dataset, model_name="Miestas")
    save_in_revision(prop, metadata)
    metadata.level = 4
    save_in_revision(metadata)
    app.set_user(maintainer)

    objects = objects_of(history(app, dataset)[0])

    assert objects == [(str(Property.objects.get(pk=prop.pk)), None, objects[0][2])]
    assert FieldChange(label(Metadata, "level"), "3", "4") in objects[0][2].changes


def test_dataset_history_keeps_title_change_of_deleted_distribution(app: DjangoTestApp, maintainer, dataset):
    distribution = DatasetDistributionFactory(dataset=dataset)
    translation = distribution.translations.get(language_code="lt")
    old_title = translation.title
    save_in_revision(distribution, translation)
    translation.title = "Deleted distribution title"
    save_in_revision(translation)
    distribution.delete()
    app.set_user(maintainer)

    title_label = label(DatasetDistribution._parler_meta.root_model, "title")
    assert FieldChange(f"{title_label} (lt)", old_title, "Deleted distribution title") in changes_in(
        history(app, dataset)
    )


def test_dataset_history_keeps_title_change_of_deleted_language(app: DjangoTestApp, maintainer, dataset):
    dataset.set_current_language("en")
    dataset.title = "English title"
    with reversion.create_revision():
        dataset.save_translations()
    translation = dataset.translations.get(language_code="en")
    translation.title = "New English title"
    save_in_revision(translation)
    translation.delete()
    app.set_user(maintainer)

    title_label = label(Dataset._parler_meta.root_model, "title")
    assert FieldChange(f"{title_label} (en)", "English title", "New English title") in changes_in(history(app, dataset))


def test_dataset_history_metadata_only_revision_query_count_does_not_grow(app: DjangoTestApp, maintainer, organization):
    def queries_for(count: int) -> int:
        dataset = DatasetFactory(organization=organization)
        model = ModelFactory(dataset=dataset, metadata_version=None)
        add_metadata(model, dataset, name="Miestas")
        pairs = [make_property(dataset, model=model) for _ in range(count)]
        save_in_revision(*[obj for pair in pairs for obj in pair])
        for _, metadata in pairs:
            metadata.level = 4
        save_in_revision(*[metadata for _, metadata in pairs])
        url = reverse("dataset-history", args=[dataset.pk])
        app.set_user(maintainer)
        app.get(url)
        with CaptureQueriesContext(connection) as queries:
            app.get(url)
        return len(queries)

    queries_for(1)
    assert queries_for(3) == queries_for(1)


def test_dataset_history_hides_metadata_changes_from_private_period(app: DjangoTestApp, maintainer, dataset):
    prop, metadata = make_property(dataset)
    metadata.visibility = Metadata.PRIVATE
    save_in_revision(prop, metadata)
    metadata.visibility = Metadata.VISIBILITY_PUBLIC
    metadata.level = 4
    save_in_revision(metadata)
    app.set_user(maintainer)

    objects = objects_of(history(app, dataset)[0])

    assert len(objects) == 1
    assert objects[0][2] is None


def test_dataset_history_staff_sees_metadata_changes_from_private_period(app: DjangoTestApp, dataset):
    prop, metadata = make_property(dataset)
    metadata.visibility = Metadata.PRIVATE
    save_in_revision(prop, metadata)
    metadata.visibility = Metadata.VISIBILITY_PUBLIC
    metadata.level = 4
    save_in_revision(metadata)
    app.set_user(UserFactory(is_staff=True))

    objects = objects_of(history(app, dataset)[0])

    assert FieldChange(label(Metadata, "level"), "3", "4") in objects[0][2].changes
