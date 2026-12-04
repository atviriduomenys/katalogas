"""The dependency walk reads the element rows and the pins, not `Metadata` or `Model` (spec 6.1, 6.4; task 36).

The consumer's `ref` names a model of the provider. The walk resolves it in the version the consumer pins, else in the
latest released version of the provider (the default pin, D-063).
"""

import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from tests.structure.test_manifest_dependencies import A_CSV, GROUP, HEADER, PREFIXES, _dataset, _dependency, _import
from vitrina.structure.models import Version
from vitrina.structure.services import add_relation, create_draft, latest_released_version, pin_relation

CONSUMER_CSV = (
    HEADER
    + f",{GROUP}consumer,,,,,,,,,,,,,,,,Consumer,\n"
    + PREFIXES
    + ",,,,Office,,,id,,,,,,,,,,\n"
    + ",,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifier,\n"
    + ",,,,,region,ref,/datasets/gov/dep/a/Region,,,,4,,,open,,,Region,\n"
)
REGION = f"{GROUP}a/Region"


def _release(version: Version, major: int) -> Version:
    Version.objects.filter(pk=version.pk).update(draft=False, major=major, minor=0, patch=0)
    return Version.objects.get(pk=version.pk)


def _consumer_rows(consumer: Version) -> list[dict]:
    return consumer.dataset.get_dependent_models(version=consumer)


@pytest.fixture
def provider_v1():
    """The provider's first release: its draft is released before the consumer is imported, so the import resolves."""
    provider = _dataset(f"{GROUP}a")
    draft = _import(provider, A_CSV)
    return provider, _release(draft, 1)


@pytest.fixture
def provider_v1_and_v2(provider_v1):
    """A second release of the provider, which shares the elements of the first (both have the model)."""
    provider, v1 = provider_v1
    v2 = create_draft(provider, parent=v1)
    return provider, v1, _release(v2, 2)


@pytest.mark.django_db
def test_walk_reads_no_metadata_or_model_table(provider_v1):
    _, v1 = provider_v1
    consumer = _import(_dataset(f"{GROUP}consumer"), CONSUMER_CSV)
    with CaptureQueriesContext(connection) as queries:
        rows = _consumer_rows(consumer)
    sql = "\n".join(query["sql"] for query in queries.captured_queries)

    assert [row["child_full_name"] for row in rows] == [REGION]
    assert "dsa_model_dependencies" not in sql
    assert not re.search(r'(FROM|JOIN) "(model|metadata)"', sql)


@pytest.mark.django_db
def test_reference_resolves_in_the_version_the_pin_names(provider_v1_and_v2):
    provider, v1, v2 = provider_v1_and_v2
    consumer = _import(_dataset(f"{GROUP}consumer"), CONSUMER_CSV)
    assert latest_released_version(provider) == v2
    add_relation(consumer, _dependency(), provider, target_version=v1)

    [row] = _consumer_rows(consumer)

    assert row["child_version_id"] == v1.pk
    assert row["child_dataset_id"] == provider.pk
    assert row["child_full_name"] == REGION
    assert row["child_element_uuid"]


@pytest.mark.django_db
def test_reference_with_no_pin_resolves_in_the_latest_released_version(provider_v1_and_v2):
    provider, v1, v2 = provider_v1_and_v2
    consumer = _import(_dataset(f"{GROUP}consumer"), CONSUMER_CSV)

    [row] = _consumer_rows(consumer)

    assert row["child_version_id"] == v2.pk
    assert row["child_full_name"] == REGION


@pytest.mark.django_db
def test_reference_with_no_pin_resolves_to_the_open_draft_when_nothing_is_released():
    _import(_dataset(f"{GROUP}a"), A_CSV)  # a draft only: no released version, so the default is the draft
    consumer = _import(_dataset(f"{GROUP}consumer"), CONSUMER_CSV)  # the legacy import writes no pin

    assert _consumer_rows(consumer) != []


@pytest.mark.django_db
def test_pin_with_no_target_gives_no_child(provider_v1):
    provider, v1 = provider_v1
    consumer = _import(_dataset(f"{GROUP}consumer"), CONSUMER_CSV)
    row = add_relation(consumer, _dependency(), provider, target_version=v1)
    pin_relation(row, None)  # a cleared pin does not fall back to the default (D-063)

    assert _consumer_rows(consumer) == []
