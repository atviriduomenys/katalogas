"""The `dependency` relation type, created by migration 0054 (semantic-layer-aprof 6.4, spec "IS extends APROF")."""

import importlib

import pytest
from django.apps import apps

from vitrina.datasets.models import Relation

pytestmark = pytest.mark.django_db

URI = "urn:example:isotc211/DS_AssociationTypeCode/dependency"


def test_migrations_create_the_dependency_row_with_its_uri_and_titles():
    relation = Relation.objects.get(name=Relation.DEPENDENCY)

    assert relation.uri == URI
    relation.set_current_language("lt")
    assert (relation.title, relation.inversive_title) == ("Depends on", "Used by")
    relation.set_current_language("en")
    assert (relation.title, relation.inversive_title) == ("Depends on", "Used by")


def test_adding_the_row_again_keeps_one_dependency_row():
    migration = importlib.import_module("vitrina.datasets.migrations.0054_add_dependency_relation")

    migration.add_dependency_relation(apps, None)
    migration.add_dependency_relation(apps, None)

    assert Relation.objects.filter(name=Relation.DEPENDENCY).count() == 1
    assert Relation.objects.get(name=Relation.DEPENDENCY).uri == URI
