"""`_get_distribution` reads the models of the dataset's current version from the element rows (task 35-1-13 unit 08, D-030, D-031)."""

import pytest

from tests.structure.helpers import add_model_element
from vitrina.api.helpers import _get_distribution
from vitrina.datasets.factories import DatasetFactory
from vitrina.resources.factories import DatasetDistributionFactory, FileFormat
from vitrina.structure import VersionStatus
from vitrina.structure.factories import VersionFactory


def _uapi_distribution(dataset):
    return DatasetDistributionFactory(
        dataset=dataset,
        format=FileFormat(title="Saugyklos API", extension="UAPI"),
        uapi_format=True,
    )


@pytest.mark.django_db
def test_uapi_distribution_is_hidden_by_a_model_element_of_the_current_version():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    add_model_element(version, "datasets/gov/ivpk/adp/Licence")
    dist = _uapi_distribution(dataset)

    assert _get_distribution(dataset, dist) is None


@pytest.mark.django_db
def test_uapi_distribution_is_shown_when_only_an_older_version_has_a_model():
    dataset = DatasetFactory()
    older = VersionFactory(dataset=dataset, draft=False, status=VersionStatus.STABLE, major=1, minor=0, patch=0)
    add_model_element(older, "datasets/gov/ivpk/adp/Licence")
    VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT, major=2, minor=0, patch=0, parent=older)
    dist = _uapi_distribution(dataset)

    assert _get_distribution(dataset, dist) is not None
