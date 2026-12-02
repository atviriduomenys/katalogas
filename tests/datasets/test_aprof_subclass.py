"""The `aprof` subclass row, created by migration 0052 (semantic-layer-aprof 4.1)."""

import importlib

import pytest
from django.apps import apps

from vitrina.datasets.models import DCATResourceSubclass

pytestmark = pytest.mark.django_db

MIGRATION = importlib.import_module("vitrina.datasets.migrations.0052_add_aprof_subclass")


def test_migrations_create_the_aprof_row_with_its_uri_and_both_languages():
    subclass = DCATResourceSubclass.objects.get(name=DCATResourceSubclass.APROF)

    assert subclass.uri == "dcat:Dataset"
    for language in ("lt", "en"):
        subclass.set_current_language(language)
        assert subclass.title
        assert subclass.description


def test_adding_the_row_again_keeps_one_aprof_row():
    MIGRATION.add_aprof_subclass(apps, None)
    MIGRATION.add_aprof_subclass(apps, None)

    assert DCATResourceSubclass.objects.filter(name=DCATResourceSubclass.APROF).count() == 1
    assert DCATResourceSubclass.objects.get(name=DCATResourceSubclass.APROF).uri == "dcat:Dataset"
