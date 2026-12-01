"""The dataset header of a version: dual write, translations, given and implied values (spec 6.2, 6.9, task 26)."""

from __future__ import annotations

import csv
import io

import pytest
from django.contrib.contenttypes.models import ContentType
from django.utils import translation

from tests.structure.test_manifest_dependencies import GROUP, _dataset, _import
from tests.structure.helpers import as_lt
from vitrina.classifiers.factories import ApplicableLegislationFactory, ConceptFactory
from vitrina.datasets.models import Dataset, DCATResourceSubclass
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.structure import VersionStatus
from vitrina.structure.header import model_visibility
from vitrina.structure.manifest import render_manifest
from vitrina.structure.manifest_build import build_manifest
from vitrina.structure.models import DatasetHeader, Metadata, Version, VersionElement
from vitrina.structure.services import create_draft, edit_element, sync_draft_headers

COLUMNS = [
    "id",
    "dataset",
    "resource",
    "base",
    "model",
    "property",
    "type",
    "ref",
    "source",
    "prepare",
    "count",
    "level",
    "status",
    "visibility",
    "access",
    "uri",
    "eli",
    "title",
    "description",
]


def _line(**cells) -> str:
    buffer = io.StringIO()
    csv.writer(buffer).writerow([cells.get(column, "") for column in COLUMNS])
    return buffer.getvalue()


def _csv(dataset: str, *, rows: list[dict] | None = None, prefixes: int = 1, **header) -> str:
    """A structure with `prefixes` structure prefixes (named apart), the dataset row with `header` cells, then `rows`."""
    text = ",".join(COLUMNS) + "\n"
    text += "".join(
        _line(type="prefix", ref=f"p{number}", uri=f"http://example.com/p{number}/") for number in range(prefixes)
    )
    text += _line(dataset=dataset, **{"title": "Pavadinimas", "description": "Aprašymas", **header})
    text += "".join(_line(**row) for row in rows or [])
    return text


def _name(slug: str) -> str:
    return f"{GROUP}{slug}"


def _set_catalogue_text(dataset: Dataset, language: str, title: str, description: str) -> None:
    dataset.set_current_language(language)
    dataset.title = title
    dataset.description = description
    dataset.save()


def _model(name: str, **cells) -> list[dict]:
    """A model row with its key property, as a structure needs one (the key is `id`)."""
    return [
        {"model": name, "ref": "id", **cells},
        {"property": "id", "type": "integer", "count": "5"},
    ]


def _header_row(version: Version) -> VersionElement:
    return VersionElement.objects.get(
        version=version, element_type=ContentType.objects.get_for_model(DatasetHeader), current_id__isnull=False
    )


def _header(version: Version) -> DatasetHeader:
    return _header_row(version).current


def _implied(version: Version) -> dict:
    """Builds the Manifest of `version` again, so the header's implied values are written, and returns them."""
    build_manifest(Version.objects.get(pk=version.pk))
    return _header_row(version).implied


def _translations(header: DatasetHeader) -> dict[str, dict[str, str]]:
    rows = header.translations.all()
    return {
        "title": {row.language_code: row.title for row in rows if row.title},
        "description": {row.language_code: row.description for row in rows if row.description},
    }


@pytest.mark.django_db
def test_import_writes_one_metadata_row_and_one_header_row_with_the_same_identity():
    dataset = _dataset(_name("dual"))
    version = _import(dataset, _csv(_name("dual"), level="4"))

    meta = Metadata.objects.get(content_type=ContentType.objects.get_for_model(Dataset), object_id=dataset.pk)
    row = _header_row(version)
    header = row.current
    assert Metadata.objects.filter(metadata_version=version, object_id=dataset.pk).count() == 1
    assert header.uuid == meta.uuid
    assert header.name == meta.name == _name("dual")
    assert row.uuid == meta.uuid
    assert row.previous_id is None and row.kind == "MINOR" and row.origin_id == version.pk
    assert header.level == 4 == meta.level_given


@pytest.mark.django_db
def test_header_index_is_the_structure_prefixes_plus_one_and_is_the_manifest_index():
    dataset = _dataset(_name("index"))
    version = _import(dataset, _csv(_name("index"), prefixes=3))

    assert _header_row(version).index == 4
    document = as_lt(render_manifest(version))
    assert document["dataset"][_header(version).name]["index"] == 4


@pytest.mark.django_db
def test_title_and_description_are_the_catalogue_values_and_the_import_changes_no_dataset_field():
    dataset = _dataset(_name("catalogue-first"))
    _set_catalogue_text(dataset, "lt", "Katalogo pavadinimas", "Katalogo aprašymas")
    _set_catalogue_text(dataset, "en", "Catalogue title", "Catalogue description")
    version = _import(dataset, _csv(_name("catalogue-first"), title="Rankinis", description="Rankinis aprašymas"))

    assert _translations(_header(version)) == {
        "title": {"lt": "Katalogo pavadinimas", "en": "Catalogue title"},
        "description": {"lt": "Katalogo aprašymas", "en": "Catalogue description"},
    }
    dataset = Dataset.objects.get(pk=dataset.pk)
    dataset.set_current_language("lt")
    assert dataset.title == "Katalogo pavadinimas"
    with translation.override("lt"):
        assert (
            as_lt(render_manifest(version))["dataset"][_header(version).name]["given"]["title"]
            == "Katalogo pavadinimas"
        )


@pytest.mark.django_db
def test_a_catalogue_edit_removes_a_language_the_catalogue_no_longer_has():
    dataset = _dataset(_name("dropped"))
    _set_catalogue_text(dataset, "lt", "Pavadinimas", "Aprašymas")
    _set_catalogue_text(dataset, "en", "Title", "Description")
    version = _import(dataset, _csv(_name("dropped")))
    # `Dataset.save` refills an empty English text from Lithuanian, so the text is cleared without saving.
    dataset.translations.filter(language_code="en").update(title="", description="")

    sync_draft_headers(dataset, _name("dropped"))

    assert _translations(_header(version)) == {
        "title": {"lt": "Pavadinimas"},
        "description": {"lt": "Aprašymas"},
    }


@pytest.mark.django_db
def test_a_catalogue_dataset_without_a_title_has_no_header_translation():
    dataset = _dataset(_name("missing-text"))
    dataset.translations.update(title="", description="")
    version = _import(dataset, _csv(_name("missing-text"), title="Rankinis", description="Rankinis aprašymas"))

    assert _header(version).translations.count() == 0


@pytest.mark.django_db
def test_a_missing_uri_or_eli_is_empty_and_a_missing_level_is_null():
    dataset = _dataset(_name("missing-uri"))
    version = _import(dataset, _csv(_name("missing-uri"), uri="", eli=""))

    header = _header(version)
    assert (header.uri, header.eli, header.level) == ("", "", None)


@pytest.mark.django_db
def test_a_catalogue_edit_changes_the_draft_header():
    dataset = _dataset(_name("catalogue"))
    version = _import(dataset, _csv(_name("catalogue"), title="Stored", description="Stored description"))
    dataset.set_current_language("lt")
    dataset.title = "Katalogo pavadinimas"
    dataset.description = "Katalogo aprašymas"
    dataset.save()

    sync_draft_headers(dataset, _name("catalogue-renamed"))

    header = _header(version)
    translations = _translations(header)
    assert header.name == _name("catalogue-renamed")
    assert translations["title"]["lt"] == "Katalogo pavadinimas"
    assert translations["description"]["lt"] == "Katalogo aprašymas"


@pytest.mark.django_db
def test_a_catalogue_edit_gives_a_draft_with_no_header_the_catalogue_header():
    """A draft with no header row gets one from the catalogue at a catalogue edit (spec 6.9, D-047)."""
    dataset = _dataset(_name("headerless"))
    dataset.set_current_language("lt")
    dataset.title = "Katalogo pavadinimas"
    dataset.description = "Katalogo aprašymas"
    dataset.save()
    # `Dataset.save` refills an empty English text from Lithuanian, so the text is cleared without saving.
    dataset.translations.filter(language_code="en").update(title="", description="")
    draft = create_draft(dataset)
    assert VersionElement.objects.filter(version=draft, current_id__isnull=False).count() == 0

    sync_draft_headers(dataset, _name("headerless-renamed"))

    header = _header(draft)
    assert header.name == _name("headerless-renamed")
    assert _translations(header) == {
        "title": {"lt": "Katalogo pavadinimas"},
        "description": {"lt": "Katalogo aprašymas"},
    }


@pytest.mark.django_db
def test_a_catalogue_edit_leaves_a_published_version_header_unchanged():
    dataset = _dataset(_name("published"))
    _set_catalogue_text(dataset, "lt", "Stored", "Stored description")
    version = _import(dataset, _csv(_name("published")))
    Version.objects.filter(pk=version.pk).update(status=VersionStatus.PRE_RELEASE)
    _set_catalogue_text(dataset, "lt", "Katalogo pavadinimas", "Katalogo aprašymas")

    sync_draft_headers(dataset, _name("published-renamed"))

    assert _header(version).name == _name("published")
    assert _translations(_header(version))["title"]["lt"] == "Stored"


@pytest.mark.django_db
def test_the_status_visibility_and_eli_cells_are_stored_in_the_header_and_not_in_metadata():
    dataset = _dataset(_name("cells"))
    version = _import(dataset, _csv(_name("cells"), status="develop", visibility="public", eli="https://a.example/law"))

    meta = Metadata.objects.get(
        metadata_version=version, content_type=ContentType.objects.get_for_model(Dataset), object_id=dataset.pk
    )
    header = _header(version)
    assert (header.status, header.visibility, header.eli) == ("develop", "public", "https://a.example/law")
    # The Metadata write is unchanged: the dataset's eli is not written there (spec 6.9).
    assert meta.eli == ""


@pytest.mark.django_db
def test_an_empty_status_cell_is_an_empty_header_status_though_metadata_gets_the_default():
    dataset = _dataset(_name("empty-status"))
    version = _import(dataset, _csv(_name("empty-status")))

    assert _header(version).status == ""


@pytest.mark.django_db
def test_an_edit_changes_only_the_language_it_names():
    dataset = _dataset(_name("edit"))
    _set_catalogue_text(dataset, "lt", "Pavadinimas", "Aprašymas")
    version = _import(dataset, _csv(_name("edit")))

    row = edit_element(version, _header_row(version).uuid, {"title": {"en": "New title"}})

    assert _translations(row.current)["title"] == {"lt": "Pavadinimas", "en": "New title"}


@pytest.mark.django_db
def test_the_access_is_implied_from_the_catalogue_access_rights():
    dataset = _dataset(_name("access"))
    version = _import(dataset, _csv(_name("access"), access="private"))
    expected = {
        Dataset.PUBLIC: "open",
        Dataset.RESTRICTED: "public",
        Dataset.NON_PUBLIC: "protected",
        Dataset.CONFIDENTIAL: "private",
        None: "",
    }
    for rights, implied in expected.items():
        dataset.access_rights = rights
        dataset.save()
        assert _implied(version)["access"] == implied
    assert _header(version).access == "private"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("codes", "implied"),
    [
        (["COMPLETED"], "completed"),
        (["DEVELOP"], "develop"),
        (["DEPRECATED"], "deprecated"),
        (["WITHDRAWN"], "withdrawn"),
        (["PLANNED"], ""),
        (["COMPLETED", "DEVELOP"], "completed"),
        (["DEVELOP", "DEPRECATED"], "develop"),
        ([], ""),
    ],
)
def test_the_status_is_the_most_complete_status_of_the_distributions(codes, implied):
    slug = "-".join(code.lower() for code in codes) or "none"
    dataset = _dataset(_name(f"status-{slug}"))
    version = _import(dataset, _csv(_name(f"status-{slug}")))
    for code in codes:
        DatasetDistributionFactory(dataset=dataset, status=ConceptFactory(code=code))

    assert _implied(version)["status"] == implied


@pytest.mark.django_db
def test_the_visibility_of_an_information_system_is_package():
    dataset = _dataset(_name("is"), subclass=DCATResourceSubclass.INFORMATION_SYSTEM)
    version = _import(dataset, _csv(_name("is")))

    assert _implied(version)["visibility"] == "package"


@pytest.mark.django_db
def test_the_visibility_of_a_dataset_is_the_highest_of_its_models():
    dataset = _dataset(_name("highest"))
    rows = (
        _model("Person", visibility="private")
        + _model("Organization", visibility="public")
        + _model("Place", visibility="protected")
    )
    version = _import(dataset, _csv(_name("highest"), rows=rows))

    assert _implied(version)["visibility"] == "public"


@pytest.mark.django_db
def test_a_dataset_with_no_models_has_the_lowest_visibility():
    dataset = _dataset(_name("no-models"))
    version = _import(dataset, _csv(_name("no-models")))

    assert _implied(version)["visibility"] == "private"


@pytest.mark.django_db
def test_a_model_without_a_visibility_takes_the_visibility_of_its_base():
    dataset = _dataset(_name("based"))
    rows = _model("Country", visibility="protected") + [{"base": "Country"}] + _model("Town")
    version = _import(dataset, _csv(_name("based"), rows=rows))
    town = VersionElement.objects.get(version=version, name__endswith="Town")

    assert model_visibility(version, town.uuid) == "protected"
    assert _implied(version)["visibility"] == "protected"


@pytest.mark.django_db
def test_the_implied_header_is_the_same_without_the_metadata_rows():
    dataset = _dataset(_name("no-metadata"))
    rows = _model("Country", visibility="protected") + [{"base": "Country"}] + _model("Town")
    version = _import(dataset, _csv(_name("no-metadata"), rows=rows))
    with_metadata = _implied(version)

    Metadata.objects.filter(metadata_version=version).delete()

    assert _implied(version) == with_metadata
    assert with_metadata["visibility"] == "protected"


@pytest.mark.django_db
def test_eli_is_the_urls_sorted_one_per_line():
    dataset = _dataset(_name("eli"))
    version = _import(dataset, _csv(_name("eli")))
    dataset.applicable_legislation.add(
        ApplicableLegislationFactory(url="https://b.example/law"),
        ApplicableLegislationFactory(url="https://a.example/law"),
    )

    assert _implied(version)["eli"] == "https://a.example/law\nhttps://b.example/law"
