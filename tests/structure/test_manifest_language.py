"""The language of a manifest file (spec 6.9, task 35-0-2): `lang` rows, language maps, one language per import and export."""

from __future__ import annotations

import csv
import io

import pytest
from unittest.mock import patch

from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils.translation import override
from django_webtest import DjangoTestApp
from factory.django import FileField
from webtest import Upload

from tests.structure.test_manifest_dependencies import HEADER
from tests.structure.test_manifest_export import _as_representative
from vitrina.cms.factories import FilerFileFactory
from vitrina.comments.models import Comment
from vitrina.datasets.factories import DatasetFactory, DatasetStructureFactory, DCATResourceSubclassFactory
from vitrina.datasets.forms import DatasetStructureImportForm
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.orgs.factories import OrganizationFactory
from vitrina.structure import VersionStatus
from vitrina.structure import spinta as adapter
from vitrina.structure.factories import VersionFactory
from vitrina.structure.manifest import COLUMNS, render_manifest
from vitrina.structure.manifest_build import build_manifest, export_csv
from vitrina.structure.imports import run_structure_import
from vitrina.structure.models import Manifest, Metadata, Model, ModelElement, StructureImport, Version, VersionElement
from vitrina.structure.release_checks import STRUCTURE_ERRORS_MESSAGE, release_problems
from vitrina.structure.semver import VersionNumber
from vitrina.structure.services import create_structure_objects, datasets_to_tabular
from vitrina.structure.tasks import build_manifest_task, run_structure_import_task
from vitrina.users.factories import UserFactory

GROUP = "datasets/gov/lang/"
COLUMN_NAMES = HEADER.strip().split(",")
MODEL = "Gyventojas"


def _line(**cells) -> str:
    buffer = io.StringIO()
    csv.writer(buffer).writerow([cells.get(column, "") for column in COLUMN_NAMES])
    return buffer.getvalue()


def _dataset(name: str) -> Dataset:
    return DatasetFactory(
        organization=OrganizationFactory(whitelisted_names=[GROUP]),
        metadata=name,
        title=name.rsplit("/", 1)[-1],
        description="",
        subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.DATASET),
    )


def _file(name: str, lang_rows: bool = True, **model_cells) -> str:
    """A structure with one model, its key property, and (optionally) a `lang` row under the model and the property."""
    model_cells = {"title": "Asmuo", "description": "Lt aprašymas", **model_cells}
    text = HEADER
    text += _line(dataset=name, title="Pavadinimas", description="Aprašymas")
    text += _line(model=MODEL, ref="id", **model_cells)
    if lang_rows:
        text += _line(type="lang", ref="en", title="Person (en)")
    text += _line(property="id", type="integer", count="5", title="ID")
    if lang_rows:
        text += _line(type="lang", ref="en", title="Identifier (en)")
    return text


def _import(dataset: Dataset, text: str, language: str, version: Version | None = None) -> Version:
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=text)), dataset=dataset
    )
    dataset.current_structure = structure
    dataset.save()
    version = create_structure_objects(structure, version, language=language)
    build_manifest(version)
    return version


def _model_row(version: Version) -> ModelElement:
    row = VersionElement.objects.get(
        version=version,
        element_type=ContentType.objects.get_for_model(ModelElement),
        current_id__isnull=False,
    )
    return row.current


def _texts(element) -> dict[str, dict[str, str]]:
    rows = element.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


def _comments(version: Version) -> list[str]:
    return list(
        Comment.objects.filter(object_id=version.pk, type=Comment.STRUCTURE_ERROR).values_list("body", flat=True)
    )


def _model_document(version: Version) -> dict:
    return next(iter(Manifest.objects.get(version=version).document["model"].values()))


@pytest.mark.django_db
def test_lang_rows_are_not_stored_and_each_gives_an_error_comment():
    dataset = _dataset(GROUP + "errors")
    version = _import(dataset, _file(GROUP + "errors"), "lt")

    errors = _comments(version)
    assert len(errors) == 2
    assert any("Person (en)" in body for body in errors)
    assert any("Identifier (en)" in body for body in errors)
    assert "en" not in _texts(_model_row(version))["title"]
    assert not any(model.__name__ == "Lang" for model in apps.get_models())


@pytest.mark.django_db
def test_lang_errors_survive_a_post_processing_run_and_the_next_import_replaces_them():
    dataset = _dataset(GROUP + "replace")
    version = _import(dataset, _file(GROUP + "replace"), "lt")
    assert len(_comments(version)) == 2

    build_manifest(version)
    assert len(_comments(version)) == 2

    version = _import(dataset, _file(GROUP + "replace", lang_rows=False), "lt", version)
    assert _comments(version) == []
    assert Manifest.objects.get(version=version).import_errors == []


@pytest.mark.django_db
def test_import_in_english_writes_only_english_texts():
    dataset = _dataset(GROUP + "isolated")
    version = _import(dataset, _file(GROUP + "isolated", lang_rows=False), "lt")
    _import(dataset, _file(GROUP + "isolated", lang_rows=False, title="Person", description=""), "en", version)

    texts = _texts(_model_row(version))
    assert texts["title"] == {"lt": "Asmuo", "en": "Person"}
    assert texts["description"] == {"lt": "Lt aprašymas"}


@pytest.mark.django_db
def test_an_empty_cell_removes_only_the_texts_of_its_language():
    dataset = _dataset(GROUP + "empty")
    version = _import(dataset, _file(GROUP + "empty", lang_rows=False), "lt")
    _import(dataset, _file(GROUP + "empty", lang_rows=False, title="Person"), "en", version)

    _import(dataset, _file(GROUP + "empty", lang_rows=False, title=""), "en", version)

    assert _texts(_model_row(version))["title"] == {"lt": "Asmuo"}


@pytest.mark.django_db
def test_model_titles_are_stored_per_language_and_no_metadata_row_is_written():
    """The title of a model is kept per language on its element row, and the import writes no `Metadata` row (35-1-16)."""
    dataset = _dataset(GROUP + "metadata")
    version = _import(dataset, _file(GROUP + "metadata", lang_rows=False), "lt")
    model_type = ContentType.objects.get_for_model(Model)

    _import(dataset, _file(GROUP + "metadata", lang_rows=False, title="Person"), "en", version)
    assert _texts(_model_row(version))["title"] == {"lt": "Asmuo", "en": "Person"}

    _import(dataset, _file(GROUP + "metadata", lang_rows=False, title="Asmuo 2"), "lt", version)
    assert _texts(_model_row(version))["title"] == {"lt": "Asmuo 2", "en": "Person"}
    assert not Metadata.objects.filter(metadata_version=version, content_type=model_type).exists()


@pytest.mark.django_db
def test_manifest_document_holds_language_maps_for_every_element():
    dataset = _dataset(GROUP + "maps")
    version = _import(dataset, _file(GROUP + "maps", lang_rows=False), "lt")
    _import(dataset, _file(GROUP + "maps", lang_rows=False, title="Person", description=""), "en", version)

    model = _model_document(version)
    assert model["given"]["title"] == {"lt": "Asmuo", "en": "Person"}
    assert model["given"]["description"] == {"lt": "Lt aprašymas"}
    assert model["given"]["id"]
    header = next(iter(Manifest.objects.get(version=version).document["dataset"].values()))
    assert "Pavadinimas" not in header["given"]["title"].values()


@pytest.mark.django_db
def test_render_manifest_does_not_depend_on_the_ui_language():
    dataset = _dataset(GROUP + "render")
    version = _import(dataset, _file(GROUP + "render", lang_rows=False), "lt")
    _import(dataset, _file(GROUP + "render", lang_rows=False, title="Person"), "en", version)

    with override("lt"):
        lt = render_manifest(version)
    with override("en"):
        en = render_manifest(version)

    assert lt == en


def test_flatten_takes_one_language_and_unflatten_merges_them_back():
    document = {
        "spinta": {"version": "x", "format": 1},
        "manifest": {"<memory>": {"index": None, "given": None, "implied": None, "errors": []}},
        "model": {
            "A": {
                "index": 1,
                "parent": {"type": "manifest", "path": "<memory>"},
                "given": {"title": {"lt": "A", "en": "AA"}, "level": "4"},
                "implied": None,
                "errors": [],
            },
            "B": {
                "index": 2,
                "parent": {"type": "manifest", "path": "<memory>"},
                "given": {"title": {"lt": "B"}},
                "implied": {"description": {"lt": "x"}},
                "errors": [],
            },
        },
    }
    snapshot = repr(document)

    english = adapter.flatten(document, "en")
    lithuanian = adapter.flatten(document, "lt")

    assert english["model"]["A"]["given"] == {"title": "AA", "level": "4"}
    assert english["model"]["B"]["given"] == {}
    assert lithuanian["model"]["B"]["given"] == {"title": "B"}
    assert repr(document) == snapshot
    assert adapter.unflatten({"lt": lithuanian, "en": english}) == document


@pytest.mark.django_db
def test_datasets_to_tabular_takes_the_language_of_the_catalogue_title():
    dataset = _dataset(GROUP + "oracle")
    dataset.set_current_language("lt")
    dataset.title = "Katalogo pavadinimas"
    dataset.save()
    dataset.set_current_language("en")
    dataset.title = "Catalogue title"
    dataset.save()
    version = _import(dataset, _file(GROUP + "oracle", lang_rows=False), "lt")

    def title_of(language: str) -> str:
        rows = list(datasets_to_tabular(Dataset.objects.get(pk=dataset.pk), version=version, language=language))
        return next(row["title"] for row in rows if row.get("title"))

    assert title_of("en") == "Catalogue title"
    assert title_of("lt") == "Katalogo pavadinimas"


@pytest.mark.django_db
def test_csv_export_takes_the_language_and_has_no_language_column():
    dataset = _dataset(GROUP + "csv")
    version = _import(dataset, _file(GROUP + "csv", lang_rows=False), "lt")
    _import(dataset, _file(GROUP + "csv", lang_rows=False, title="Person"), "en", version)
    document = Manifest.objects.get(version=version).document

    english = export_csv(document, "en").decode("utf-8")
    lithuanian = export_csv(document, "lt").decode("utf-8")

    header = next(csv.reader(io.StringIO(english)))
    assert header == COLUMNS
    assert "Person" in english and "Asmuo" not in english
    assert "Asmuo" in lithuanian and "Person" not in lithuanian


@pytest.mark.django_db
def test_export_view_takes_the_language_parameter(app: DjangoTestApp):
    dataset = _dataset(GROUP + "view")
    version = _import(dataset, _file(GROUP + "view", lang_rows=False), "lt")
    _import(dataset, _file(GROUP + "view", lang_rows=False, title="Person"), "en", version)
    _as_representative(app, dataset)
    url = reverse("dataset-structure-export", args=[dataset.pk, version.pk])

    english = app.get(url, {"language": "en"})
    default = app.get(url)
    unknown = app.get(url, {"language": "de"}, expect_errors=True)

    assert english.status_code == 200
    assert "Person" in english.text and "Asmuo" not in english.text
    assert "_en.csv" in english["Content-Disposition"]
    assert default.status_code == 200
    assert "Asmuo" in default.text
    assert unknown.status_code == 400


def test_import_form_takes_a_language_of_the_application_only():
    form = DatasetStructureImportForm(data={"language": "de"})

    assert "language" in form.errors
    choices = DatasetStructureImportForm().fields["language"].choices
    assert [code for code, _name in choices] == ["lt", "en"]


@pytest.mark.django_db
def test_an_ignored_lang_row_blocks_the_release_until_the_next_import():
    dataset = _dataset(GROUP + "release")
    version = _import(dataset, _file(GROUP + "release"), "lt")

    problems = release_problems(version, VersionNumber(1, 0, 0))
    assert STRUCTURE_ERRORS_MESSAGE in [problem.message for problem in problems]

    _import(dataset, _file(GROUP + "release", lang_rows=False), "lt", version)
    problems = release_problems(version, VersionNumber(1, 0, 0))
    assert STRUCTURE_ERRORS_MESSAGE not in [problem.message for problem in problems]


@pytest.mark.django_db
def test_an_import_in_one_language_gives_the_export_of_the_same_file_without_its_lang_rows():
    with_lang = _dataset(GROUP + "round-a")
    without_lang = _dataset(GROUP + "round-b")
    first = _import(with_lang, _file(GROUP + "round-a"), "en")
    second = _import(without_lang, _file(GROUP + "round-b", lang_rows=False), "en")

    def english_rows(version: Version) -> list[dict]:
        text = export_csv(Manifest.objects.get(version=version).document, "en").decode("utf-8")
        return [row for row in csv.DictReader(io.StringIO(text)) if row["id"]]

    def cells(version: Version) -> list[dict]:
        """The rows without ids. The dataset row loses its name, title and description: the catalogue sets those."""
        rows = []
        for row in english_rows(version):
            row = {k: v for k, v in row.items() if k != "id"}
            if row["dataset"]:
                row = {k: v for k, v in row.items() if k not in ("dataset", "title", "description")}
            rows.append(row)
        return rows

    assert cells(first) == cells(second)


@pytest.mark.django_db
def test_import_form_has_the_language_of_the_ui_and_imports_in_the_chosen_one(app: DjangoTestApp):
    user = UserFactory(is_staff=True)
    dataset = _dataset(GROUP + "form")
    version = VersionFactory(dataset=dataset, status=VersionStatus.DRAFT)
    app.set_user(user)
    page = app.get(reverse("dataset-structure-import", args=[dataset.pk, version.pk]))
    form = page.forms["dataset-structure-form"]

    assert form["language"].value == "lt"
    form["language"] = "en"
    form["file"] = Upload("file.csv", _file(GROUP + "form", lang_rows=False, title="Person").encode())
    assert form.submit().status_code == 302
    record = StructureImport.objects.get()
    with patch.object(run_structure_import_task, "apply_async"), patch.object(build_manifest_task, "apply_async"):
        run_structure_import(record.pk, record.task_id)

    model = ModelElement.objects.get(translations__language_code="en", translations__title="Person")
    assert model.safe_translation_getter("title", language_code="en") == "Person"
