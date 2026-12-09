import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp
from hitcount.models import HitCount

from vitrina.classifiers.factories import CategoryFactory
from vitrina.datasets.factories import DatasetFactory, DatasetGroupFactory, DatasetGroupCategoryUriFactory
from vitrina.datasets.models import Dataset, DatasetGroup
from vitrina.resources.factories import DatasetDistributionFactory, FileFormat, UapiFormat
from vitrina.structure.factories import ModelFactory


@pytest.mark.django_db
def test_dataset_list_shows_the_real_hit_count(app: DjangoTestApp):
    dataset = DatasetFactory()
    HitCount.objects.create(
        content_type=ContentType.objects.get_for_model(Dataset),
        object_pk=dataset.pk,
        hits=4471,
    )

    response = app.get(reverse("dataset-list"))

    assert response.context["rows"][0].hits == 4471
    assert "4471" in response.text


@pytest.mark.django_db
def test_dataset_list_shows_the_dataservice_formats(app: DjangoTestApp):
    for title in ["CSV", "JSON", "JSONL"]:
        FileFormat(title=title, extension=title)
    dataset = DatasetFactory()
    DatasetDistributionFactory(dataset=dataset, format=UapiFormat())
    ModelFactory(metadata_version__dataset=dataset)

    response = app.get(reverse("dataset-list"))

    shown = [str(fmt) for fmt in response.context["rows"][0].formats]
    assert shown == [str(fmt) for fmt in dataset.distinct_formats]
    assert {"CSV", "JSON", "JSONL"}.issubset(set(shown))


@pytest.mark.django_db
def test_dataset_list_hvd_dataset(app: DjangoTestApp):
    group = DatasetGroupFactory(name=DatasetGroup.HVD)
    category = CategoryFactory()
    DatasetGroupCategoryUriFactory(category=category, group=group)
    dataset = DatasetFactory()
    dataset.category.add(category)

    response = app.get(reverse("dataset-list"))

    assert response.context["rows"][0].has_hvd_group is True


@pytest.mark.django_db
def test_dataset_list_non_hvd_dataset(app: DjangoTestApp):
    group = DatasetGroupFactory(name="not_hvd")
    category = CategoryFactory()
    DatasetGroupCategoryUriFactory(category=category, group=group)
    dataset = DatasetFactory()
    dataset.category.add(category)

    response = app.get(reverse("dataset-list"))

    assert response.context["rows"][0].has_hvd_group is False
