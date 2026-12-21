import json

import pytest
import reversion
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from reversion.models import Version

from vitrina.classifiers.factories import CategoryFactory, FrequencyFactory, StatusFactory
from vitrina.datasets.factories import DatasetFactory
from vitrina.datasets.models import Dataset, DatasetAttribution, DatasetRelation, EndpointDescription
from vitrina.history import FieldChange, VersionDiff, build_diffs, object_label, word_diff
from vitrina.plans.models import Plan
from vitrina.resources.models import DatasetDistribution
from vitrina.structure.factories import MetadataFactory, ModelFactory, PropertyFactory
from vitrina.structure.models import Metadata, Model, Property

pytestmark = pytest.mark.django_db

METADATA_FIELDS = ["name", "access", "status"]


@pytest.fixture
def metadata_fields(monkeypatch):
    monkeypatch.setattr(Metadata, "HISTORY_FIELDS", METADATA_FIELDS, raising=False)


def save_version(obj) -> Version:
    with reversion.create_revision():
        obj.save()
    return Version.objects.get_for_object(obj).first()


def label(model, field_name: str) -> str:
    return str(model._meta.get_field(field_name).verbose_name)


def make_metadata(**kwargs) -> Metadata:
    prop = PropertyFactory()
    return MetadataFactory(
        content_type=ContentType.objects.get_for_model(prop),
        object_id=prop.pk,
        dataset=prop.model.dataset,
        **kwargs,
    )


def edit_fields(version: Version, **changes) -> None:
    data = json.loads(version.serialized_data)
    for key, value in changes.items():
        if value is ...:
            data[0]["fields"].pop(key)
        else:
            data[0]["fields"][key] = value
    version.serialized_data = json.dumps(data)
    version.save()


def test_build_diffs__changed_field(metadata_fields):
    metadata = make_metadata(name="a")
    save_version(metadata)
    metadata.name = "b"
    new = save_version(metadata)

    diffs = build_diffs([new])

    assert diffs[new.pk] == VersionDiff(created=False, changes=[FieldChange(label(Metadata, "name"), "a", "b")])


def test_build_diffs__first_version_is_created(metadata_fields):
    first = save_version(make_metadata())

    assert build_diffs([first])[first.pk] == VersionDiff(created=True, changes=[])


def test_build_diffs__field_not_in_allowlist_is_hidden(metadata_fields):
    metadata = make_metadata(uri="old")
    save_version(metadata)
    metadata.uri = "new"
    new = save_version(metadata)

    assert build_diffs([new])[new.pk].changes == []


def test_build_diffs__model_without_allowlist_is_absent():
    status = StatusFactory()
    save_version(status)
    status.title = "other"
    new = save_version(status)

    assert new.pk not in build_diffs([new])


def test_build_diffs__choice_shows_label(metadata_fields):
    metadata = make_metadata(access=Metadata.PRIVATE)
    save_version(metadata)
    metadata.access = Metadata.OPEN
    new = save_version(metadata)

    choices = dict(Metadata._meta.get_field("access").flatchoices)
    assert build_diffs([new])[new.pk].changes == [
        FieldChange(label(Metadata, "access"), str(choices[Metadata.PRIVATE]), str(choices[Metadata.OPEN]))
    ]


def test_build_diffs__fk_shows_label(metadata_fields):
    metadata = make_metadata()
    save_version(metadata)
    status = StatusFactory()
    metadata.status = status
    new = save_version(metadata)

    assert build_diffs([new])[new.pk].changes == [FieldChange(label(Metadata, "status"), "", str(status))]


def test_build_diffs__deleted_fk_shows_raw_id(metadata_fields):
    metadata = make_metadata()
    save_version(metadata)
    status = StatusFactory()
    metadata.status = status
    new = save_version(metadata)
    status_pk = status.pk
    metadata.status = None
    metadata.save()
    status.delete()

    assert build_diffs([new])[new.pk].changes == [FieldChange(label(Metadata, "status"), "", str(status_pk))]


def test_build_diffs__key_missing_in_old_version_is_skipped(metadata_fields):
    metadata = make_metadata(name="a")
    old = save_version(metadata)
    metadata.name = "b"
    new = save_version(metadata)
    edit_fields(old, name=...)

    assert build_diffs([new])[new.pk].changes == []


def test_build_diffs__empty_previous_data_gives_no_diff(metadata_fields):
    metadata = make_metadata(name="a")
    old = save_version(metadata)
    metadata.name = "b"
    new = save_version(metadata)
    old.serialized_data = ""
    old.save()

    assert new.pk not in build_diffs([new])


def test_build_diffs__m2m_order_is_not_a_change(monkeypatch):
    monkeypatch.setattr(Dataset, "HISTORY_FIELDS", ["category"], raising=False)
    dataset = DatasetFactory()
    dataset.category.set([CategoryFactory(), CategoryFactory()])
    old = save_version(dataset)
    new = save_version(dataset)
    ids = json.loads(old.serialized_data)[0]["fields"]["category"]
    edit_fields(old, category=list(reversed(ids)))

    assert build_diffs([new])[new.pk].changes == []


def test_build_diffs__m2m_shows_labels(monkeypatch):
    monkeypatch.setattr(Dataset, "HISTORY_FIELDS", ["category"], raising=False)
    dataset = DatasetFactory()
    save_version(dataset)
    first, second = CategoryFactory(), CategoryFactory()
    dataset.category.set([first, second])
    new = save_version(dataset)

    change = build_diffs([new])[new.pk].changes[0]
    assert change.old == ""
    assert sorted(change.new.split(", ")) == sorted([str(first), str(second)])


def test_build_diffs__translation_label_has_language():
    dataset = DatasetFactory()
    translation = dataset.translations.get(language_code="lt")
    translation.title = "Old"
    save_version(translation)
    translation.title = "New"
    new = save_version(translation)

    title_label = label(Dataset._parler_meta.root_model, "title")
    assert build_diffs([new])[new.pk].changes == [FieldChange(f"{title_label} (lt)", "Old", "New")]


def test_build_diffs__query_count_does_not_grow(metadata_fields):
    def changed_versions(count: int) -> list[Version]:
        versions = []
        for index in range(count):
            metadata = make_metadata(name="a", status=StatusFactory())
            save_version(metadata)
            metadata.name = f"b{index}"
            metadata.status = StatusFactory()
            versions.append(save_version(metadata))
        return versions

    two, ten = changed_versions(2), changed_versions(10)
    with CaptureQueriesContext(connection) as small:
        build_diffs(two)
    with CaptureQueriesContext(connection) as large:
        build_diffs(ten)
    assert len(large.captured_queries) == len(small.captured_queries)


@pytest.mark.parametrize(
    "model",
    [
        Dataset,
        DatasetDistribution,
        DatasetAttribution,
        DatasetRelation,
        EndpointDescription,
        Metadata,
        Model,
        Property,
        Plan,
    ],
)
def test_history_fields_are_real_fields(model):
    names = {field.name for field in model._meta.get_fields()}
    assert model.HISTORY_FIELDS
    assert set(model.HISTORY_FIELDS) <= names


def test_history_fields_hide_internal_dataset_fields():
    internal = {
        "priority_score",
        "structure_data",
        "internal_id",
        "meta",
        "download_count",
        "financing_plan_id",
        "path",
        "numchild",
    }
    assert not internal & set(Dataset.HISTORY_FIELDS)


def test_build_diffs__tags_show_names(monkeypatch):
    monkeypatch.setattr(Dataset, "HISTORY_FIELDS", ["tags"], raising=False)
    dataset = DatasetFactory()
    dataset.tags = "alpha"
    save_version(dataset)
    dataset.tags = "alpha, beta"
    new = save_version(dataset)

    assert build_diffs([new])[new.pk].changes == [FieldChange(label(Dataset, "tags"), "alpha", "alpha, beta")]


def test_build_diffs__label_error_shows_raw_id(metadata_fields, monkeypatch):
    metadata = make_metadata()
    save_version(metadata)
    status = StatusFactory()
    metadata.status = status
    new = save_version(metadata)

    def broken_str(self):
        raise AttributeError("content_object is None")

    monkeypatch.setattr(type(status), "__str__", broken_str)

    assert build_diffs([new])[new.pk].changes == [FieldChange(label(Metadata, "status"), "", str(status.pk))]


def test_build_diffs__new_translation_lists_its_values():
    dataset = DatasetFactory()
    with reversion.create_revision():
        dataset.set_current_language("de")
        dataset.title = "Neuer Titel"
        dataset.save_translations()
    new = Version.objects.get_for_object(dataset.translations.get(language_code="de")).first()

    title_label = label(Dataset._parler_meta.root_model, "title")
    diff = build_diffs([new])[new.pk]
    assert diff.created
    assert FieldChange(f"{title_label} (de)", "", "Neuer Titel") in diff.changes


def test_word_diff_marks_changed_words():
    assert word_diff("one two three", "one four three") == (
        ("equal", "one "),
        ("delete", "two "),
        ("insert", "four "),
        ("equal", "three"),
    )


def test_build_diffs__long_text_has_word_segments(monkeypatch):
    monkeypatch.setattr(Metadata, "HISTORY_FIELDS", ["description"], raising=False)
    old_text = "word " * 50 + "old ending"
    metadata = make_metadata(description=old_text)
    save_version(metadata)
    metadata.description = "word " * 50 + "new ending"
    new = save_version(metadata)

    change = build_diffs([new])[new.pk].changes[0]
    assert (change.old, change.new) == (old_text, metadata.description)
    assert ("delete", "old ") in change.segments
    assert ("insert", "new ") in change.segments


def test_build_diffs__short_text_has_no_segments(metadata_fields):
    metadata = make_metadata(name="a")
    save_version(metadata)
    metadata.name = "b c"
    new = save_version(metadata)

    assert build_diffs([new])[new.pk].changes[0].segments == ()


def test_build_diffs__very_long_text_has_no_segments(monkeypatch):
    monkeypatch.setattr(Metadata, "HISTORY_FIELDS", ["description"], raising=False)
    metadata = make_metadata(description="word " * 2000)
    save_version(metadata)
    metadata.description = "word " * 2000 + "end"
    new = save_version(metadata)

    change = build_diffs([new])[new.pk].changes[0]
    assert change.segments == ()
    assert change.new == metadata.description


def test_object_label__str_that_is_not_text_falls_back_to_pk():
    frequency = FrequencyFactory(title=None)

    assert object_label(frequency) == str(frequency.pk)


def test_build_diffs__ref_model_labels_use_fixed_queries():
    def queries_for(count: int) -> int:
        versions = []
        for _ in range(count):
            prop = PropertyFactory()
            save_version(prop)
            ref_model = ModelFactory(dataset=prop.model.dataset)
            MetadataFactory(
                content_type=ContentType.objects.get_for_model(ref_model),
                object_id=ref_model.pk,
                dataset=ref_model.dataset,
                name="Ref",
            )
            prop.ref_model = ref_model
            versions.append(save_version(prop))
        with CaptureQueriesContext(connection) as queries:
            build_diffs(versions)
        return len(queries)

    queries_for(1)
    assert queries_for(3) == queries_for(1)
