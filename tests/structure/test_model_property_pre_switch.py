"""An edit of a model or a property written before the stop keeps its `Metadata` rows (spec 6.9, D-066, task 35-1-16)."""

from __future__ import annotations

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django_webtest import DjangoTestApp

from tests.structure.helpers import restore_legacy_metadata
from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import _dataset, _import
from vitrina.structure.models import Metadata, Model, ModelElement, Property, PropertyElement, VersionElement
from vitrina.users.factories import UserFactory


def _element_title(version, element_model: type, name: str) -> str:
    row = next(
        row
        for row in VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(element_model), current_id__isnull=False
        )
        if row.current.name.endswith(name)
    )
    return row.current.safe_translation_getter("title", any_language=True)


@pytest.mark.django_db
def test_an_edit_of_a_pre_switch_model_and_property_keeps_their_metadata_rows(app: DjangoTestApp):
    app.set_user(UserFactory(is_staff=True))
    slug = _name("pre-switch-edit")
    dataset = _dataset(slug)
    version = _import(
        dataset,
        _csv(slug, rows=[*_model("Person", title="Asmuo"), {"property": "code", "type": "string", "title": "Kodas"}]),
    )
    restore_legacy_metadata(version)  # the rows the import wrote before the stop (35-1-16)
    kinds = [ContentType.objects.get_for_model(Model), ContentType.objects.get_for_model(Property)]
    before = list(Metadata.objects.filter(dataset=dataset, content_type__in=kinds).order_by("pk").values())
    assert before

    form = app.get(reverse("model-update", args=[dataset.pk, version.pk, "Person"])).forms["model-form"]
    form["title"] = "Žmogus"
    form.submit()
    form = app.get(reverse("property-update", args=[dataset.pk, version.pk, "Person", "code"])).forms["property-form"]
    form["title"] = "Kodas keičiamas"
    form.submit()

    assert list(Metadata.objects.filter(dataset=dataset, content_type__in=kinds).order_by("pk").values()) == before
    assert _element_title(version, ModelElement, "/Person") == "Žmogus"
    assert _element_title(version, PropertyElement, "code") == "Kodas keičiamas"
