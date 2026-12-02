"""The resource row of a version: dual write, the render, the index, the fallback, the implicit UAPI distribution and
the backfill (spec 6.2, 6.5, 6.8 Phase 3; task 34)."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps as django_apps
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import connection

from tests.structure.helpers import add_distribution_element
from tests.structure.test_dataset_header import _csv, _model, _name
from tests.structure.test_manifest_dependencies import GROUP, _dataset, _import
from tests.structure.helpers import as_lt
from vitrina.classifiers.factories import ConceptFactory
from vitrina.datasets.factories import DatasetFactory, DCATResourceSubclassFactory
from vitrina.orgs.factories import OrganizationFactory
from vitrina.datasets.form_helpers import UAPI_CONCEPT_CODE
from vitrina.datasets.models import DCATResourceSubclass, Dataset
from vitrina.resources.factories import DatasetDistributionFactory, FileFormat
from vitrina.resources.models import DatasetDistribution
from vitrina.structure.manifest import render_manifest
from vitrina.structure.models import (
    DistributionElement,
    Metadata,
    Model,
    Version,
    VersionElement,
)
from vitrina.structure.services import (
    create_draft,
    create_or_get_uapi_format,
    delete_element,
    edit_element,
    sync_distribution_element,
)


backfill = importlib.import_module("vitrina.structure.migrations.0049_distribution_element_backfill")

RES_ID = "5c1e0a8e-2222-4a6b-8f7a-000000000001"


def _resource(name: str = "r1", **cells) -> dict:
    """A resource row, as the table writes it: it applies to the models that follow it."""
    return {"resource": name, "type": "csv", "source": f"http://example.com/{name}.csv", **cells}


def _distribution_type() -> ContentType:
    return ContentType.objects.get_for_model(DistributionElement)


def _rows(version: Version):
    return VersionElement.objects.filter(version=version, element_type=_distribution_type(), current_id__isnull=False)


def _metas(version: Version) -> list[Metadata]:
    return list(
        Metadata.objects.filter(
            content_type=ContentType.objects.get_for_model(DatasetDistribution), metadata_version=version
        )
    )


def _translations(element: DistributionElement) -> dict[str, dict[str, str]]:
    texts = {
        "title": {row.language_code: row.title for row in element.translations.all() if row.title},
        "description": {row.language_code: row.description for row in element.translations.all() if row.description},
    }
    return {name: map_ for name, map_ in texts.items() if map_}


def _forget() -> None:
    """Makes the resource rows look like old ones: none, as before the import wrote them."""
    VersionElement.objects.filter(element_type=_distribution_type()).delete()
    DistributionElement.objects.all().delete()


@pytest.fixture
def no_name_indexes():
    """0049 writes its rows before the name copies exist (migration 0053), so the partial indexes are dropped here."""
    with connection.cursor() as cursor:
        cursor.execute("DROP INDEX IF EXISTS version_element_dist_name_uniq")
        cursor.execute("DROP INDEX IF EXISTS version_element_scope_name_uniq")


def _released(version: Version) -> Version:
    Version.objects.filter(pk=version.pk).update(draft=False, major=1, minor=0, patch=0)
    version.refresh_from_db()
    return version


def _uapi_service():
    """A UAPI data service, as `is_uapi_service` reads it (spec 5.5)."""
    return Dataset.objects.get(
        pk=DatasetFactory(
            organization=OrganizationFactory(whitelisted_names=[GROUP]),
            metadata=_name("uapi-service"),
            title="Service",
            description="",
            subclass=DCATResourceSubclassFactory(name=DCATResourceSubclass.SERVICE),
            conforms_to=ConceptFactory(code=UAPI_CONCEPT_CODE),
        ).pk
    )


@pytest.mark.django_db
def test_import_writes_one_metadata_row_and_one_distribution_row_with_the_same_content():
    dataset = _dataset(_name("res-dual"))
    version = _import(
        dataset,
        _csv(
            _name("res-dual"),
            rows=[
                _resource(
                    "r1",
                    title="Res",
                    description="Aprašymas",
                    level="3",
                    access="public",
                    prepare="http(body: xml)",
                    uri="dct:x",
                )
            ],
        ),
    )

    [meta] = _metas(version)
    [row] = _rows(version)
    element = row.current
    assert element.uuid == meta.uuid == row.uuid
    assert (element.name, meta.name) == ("r1", "r1")
    assert (element.type, meta.type) == ("csv", "csv")
    assert (element.ref, meta.ref) == ("", "")
    assert (element.source, meta.source) == ("http://example.com/r1.csv", "http://example.com/r1.csv")
    assert element.prepare == meta.prepare == "http(body: xml)"
    assert (element.access, meta.access) == ("public", 2)
    assert element.level_given == meta.level_given == 3
    assert element.uri == meta.uri == "dct:x"
    assert _translations(element) == {"title": {"lt": "Res"}, "description": {"lt": "Aprašymas"}}
    assert (row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk)
    assert row.index is not None


@pytest.mark.django_db
def test_the_row_title_is_the_one_the_export_writes():
    """The export writes the distribution's translation: the title falls back to the dataset's, not the empty cell."""
    dataset = _dataset(_name("res-title"))
    version = _import(dataset, _csv(_name("res-title"), title="Rinkinys", rows=[_resource("r1")]))

    [row] = _rows(version)
    [distribution] = DatasetDistribution.objects.filter(dataset=dataset, metadata_version=version)

    assert distribution.safe_translation_getter("title", any_language=True) == "Rinkinys"
    assert _translations(row.current) == {"title": {"lt": "Rinkinys"}}


@pytest.mark.django_db
def test_import_writes_no_metadata_row_for_a_distribution():
    """The import writes the resource row and the legacy distribution, which holds the row's uuid, and no `Metadata` row."""
    dataset = _dataset(_name("res-no-meta"))
    version = _import(dataset, _csv(_name("res-no-meta"), rows=[_resource("r1", title="Res"), _resource("r2")]))

    rows = list(_rows(version))
    distributions = list(DatasetDistribution.objects.filter(dataset=dataset, metadata_version=version))
    assert len(rows) == len(distributions) == 2
    assert {distribution.element_uuid for distribution in distributions} == {row.uuid for row in rows}
    assert _metas(version) == []
    assert not Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(DatasetDistribution),
        object_id__in=[distribution.pk for distribution in distributions],
    ).exists()


@pytest.mark.django_db
def test_a_distribution_written_by_a_model_gets_its_element_uuid_and_no_metadata_row():
    dataset = _dataset(_name("res-model-no-meta"))
    version = create_draft(dataset)
    distribution = DatasetDistributionFactory(
        dataset=dataset, name="created", title="Pavadinimas", access=Metadata.PUBLIC
    )

    distribution.create_or_reuse_metadata_instance_and_assign_version(version.pk)

    [row] = _rows(version)
    distribution.refresh_from_db()
    assert row.current.name == "created"
    assert distribution.element_uuid == row.uuid
    assert not Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(DatasetDistribution), object_id=distribution.pk
    ).exists()


@pytest.mark.django_db
def test_a_resource_row_the_import_changes_is_edited_in_place():
    dataset = _dataset(_name("res-change"))
    version = _import(dataset, _csv(_name("res-change"), rows=[_resource("r1", prepare="http(body: xml)")]))

    _import(dataset, _csv(_name("res-change"), rows=[_resource("r1", prepare="http(body: csv)")]), version)

    [row] = _rows(version)
    assert row.current.prepare == "http(body: csv)"
    assert len(_rows(version)) == 1


@pytest.mark.django_db
def test_a_resource_the_import_no_longer_has_keeps_its_row_like_its_legacy_row():
    """The legacy import never deletes a distribution, so its `Metadata` row and the element row stay."""
    dataset = _dataset(_name("res-keep"))
    version = _import(dataset, _csv(_name("res-keep"), rows=[_resource("r1"), _resource("r2")]))
    assert _rows(version).count() == 2

    _import(dataset, _csv(_name("res-keep"), rows=[_resource("r1")]), version)

    assert _rows(version).count() == 2
    assert len(_metas(version)) == 2


@pytest.mark.django_db
def test_a_re_import_keeps_the_resource_uuids_when_the_metadata_rows_are_gone():
    """The uuid of a resource is its element row's, found without `Metadata`; the import reuses the legacy rows (spec 6.2)."""
    # The released first version keeps `Dataset.name` working, as in test_services.py (35-1-07).
    dataset = _dataset(_name("res-identity"))
    csv = _csv(_name("res-identity"), rows=[_resource("r1"), _resource("r2")])
    released = _import(dataset, csv)
    Version.objects.filter(pk=released.pk).update(draft=False, major=1, minor=0, patch=0)
    version = _import(dataset, csv)
    before = {row.current.name: row.uuid for row in _rows(version)}
    assert len(before) == 2

    Metadata.objects.filter(metadata_version=version).delete()
    _import(dataset, csv, version)

    assert {row.current.name: row.uuid for row in _rows(version)} == before
    assert DatasetDistribution.objects.filter(dataset=dataset, metadata_version=version).count() == 2


@pytest.mark.django_db
def test_a_distribution_that_leaves_the_version_loses_its_row():
    """A distribution leaves the version when its last model is dropped, and its row goes with it (spec 6.9, D-028)."""
    dataset = _dataset(_name("res-orphan"))
    version = _import(dataset, _csv(_name("res-orphan"), rows=[_resource("r1"), _resource("r2")]))
    assert _rows(version).count() == 2
    [distribution] = DatasetDistribution.objects.filter(
        dataset=dataset, metadata_version=version, download_url="http://example.com/r2.csv"
    )
    distribution.delete_resource_metadata_if_has_no_models()

    _import(dataset, _csv(_name("res-orphan"), rows=[_resource("r1")]), version)

    assert _rows(version).count() == 1
    assert _rows(version).get().current.name == "r1"


@pytest.mark.django_db
def test_the_element_row_follows_a_resource_edit():
    """The resource form changes the legacy row and the `Metadata` row, so the element row follows."""
    dataset = _dataset(_name("res-edit"))
    version = _import(dataset, _csv(_name("res-edit"), rows=[_resource("r1", title="Res")]))
    [uuid_] = [row.uuid for row in _rows(version)]

    sync_distribution_element(
        version,
        uuid_,
        {"name": "r1-edited", "access": "public", "level_given": 2, "title": "Redaguotas", "description": "Aprašymas"},
    )

    [row] = _rows(version)
    element = row.current
    assert element.name == "r1-edited"
    assert element.level_given == 2
    assert element.access == "public"
    assert _translations(element) == {"title": {"lt": "Redaguotas"}, "description": {"lt": "Aprašymas"}}


@pytest.mark.django_db
def test_a_version_that_is_not_a_draft_keeps_its_row():
    dataset = _dataset(_name("res-released"))
    version = _import(dataset, _csv(_name("res-released"), rows=[_resource("r1", title="Res")]))
    [uuid_] = [row.uuid for row in _rows(version)]
    _released(version)

    sync_distribution_element(version, uuid_, {"title": "Redaguotas"})

    assert _translations(_rows(version).get().current)["title"] == {"lt": "Res"}


SHARED_SOURCE = "http://example.com/shared.csv"


def _distribution_of(version: Version, uuid_: str) -> int:
    """The legacy distribution pk of a resource, read from its `Metadata` row (a test read only)."""
    return Metadata.objects.get(
        uuid=uuid_, content_type=ContentType.objects.get_for_model(DatasetDistribution), metadata_version=version
    ).object_id


@pytest.mark.django_db
def test_the_import_gives_each_distribution_the_uuid_of_its_element_row():
    dataset = _dataset(_name("res-key"))
    version = _import(dataset, _csv(_name("res-key"), rows=[_resource("r1"), _resource("r2")]))

    keys = {
        distribution.element_uuid
        for distribution in DatasetDistribution.objects.filter(dataset=dataset, metadata_version=version)
    }
    assert keys == {row.uuid for row in _rows(version)}
    assert len(keys) == 2


@pytest.mark.django_db
def test_two_resources_with_one_source_keep_their_distribution_and_uuid_when_their_order_changes():
    dataset = _dataset(_name("res-twin"))
    first, second = _resource("r1", source=SHARED_SOURCE), _resource("r2", source=SHARED_SOURCE)
    version = _import(dataset, _csv(_name("res-twin"), rows=[first, second]))
    before = {row.current.name: row.uuid for row in _rows(version)}
    distributions = {name: _distribution_of(version, uuid_) for name, uuid_ in before.items()}
    assert len(set(distributions.values())) == 2

    _import(dataset, _csv(_name("res-twin"), rows=[second, first]), version)

    assert {row.current.name: row.uuid for row in _rows(version)} == before
    assert {name: _distribution_of(version, uuid_) for name, uuid_ in before.items()} == distributions
    assert DatasetDistribution.objects.filter(dataset=dataset, metadata_version=version).count() == 2


@pytest.mark.django_db
def test_a_changed_source_keeps_the_distribution_and_its_uuid():
    dataset = _dataset(_name("res-source"))
    version = _import(dataset, _csv(_name("res-source"), rows=[_resource("r1", source="http://example.com/old.csv")]))
    [before] = _rows(version)
    [distribution] = DatasetDistribution.objects.filter(dataset=dataset, metadata_version=version)

    _import(dataset, _csv(_name("res-source"), rows=[_resource("r1", source="http://example.com/new.csv")]), version)

    [row] = _rows(version)
    [kept] = DatasetDistribution.objects.filter(dataset=dataset, metadata_version=version)
    assert (row.uuid, kept.pk) == (before.uuid, distribution.pk)
    assert kept.download_url == "http://example.com/new.csv"


@pytest.mark.django_db
def test_a_distribution_assigned_to_a_version_by_a_model_gets_its_element_uuid():
    dataset = _dataset(_name("res-assigned"))
    version = _import(dataset, _csv(_name("res-assigned"), rows=[*_model("Country")]))
    distribution = DatasetDistributionFactory(
        dataset=dataset, name="extra", type="URL", download_url="http://example.com/x"
    )

    metadata = distribution.create_or_reuse_metadata_instance_and_assign_version(version.pk)

    distribution.refresh_from_db()
    assert distribution.element_uuid == metadata.uuid


@pytest.mark.django_db
def test_backfill_gives_the_distribution_the_uuid_of_its_metadata_row_in_its_version():
    dataset = _dataset(_name("res-key-backfill"))
    version = _import(dataset, _csv(_name("res-key-backfill"), rows=[_resource("r1")]))
    [meta] = _metas(version)
    DatasetDistribution.objects.filter(dataset=dataset).update(element_uuid="")

    key_backfill = importlib.import_module("vitrina.structure.migrations.0055_distribution_element_uuid_backfill")
    key_backfill.backfill_element_uuid(django_apps, None)

    [distribution] = DatasetDistribution.objects.filter(dataset=dataset, metadata_version=version)
    assert distribution.element_uuid == meta.uuid


@pytest.mark.django_db
def test_render_reads_the_resource_from_the_element_row():
    dataset = _dataset(_name("res-reader"))
    version = _import(dataset, _csv(_name("res-reader"), rows=[_resource("r1", title="Res")]))
    [row] = _rows(version)
    edit_element(version, row.uuid, {"source": "http://example.com/new.csv"})

    doc = as_lt(render_manifest(version))

    [path] = list(doc["resource"])
    assert path == f"{_name('res-reader')}/r1"
    assert doc["resource"][path]["given"] == {
        "id": row.uuid,
        "type": "csv",
        "source": "http://example.com/new.csv",
        "title": "Res",
    }
    assert doc["resource"][path]["parent"] == {"type": "dataset", "path": _name("res-reader")}


@pytest.mark.django_db
def test_a_distribution_without_a_row_renders_from_its_metadata():
    """A distribution created outside the import has a `Metadata` row and no element row: the legacy read renders it."""
    dataset = _dataset(_name("res-fallback"))
    version = _import(dataset, _csv(_name("res-fallback"), rows=[*_model("Country")]))
    distribution = DatasetDistributionFactory(
        dataset=dataset,
        name="extra",
        type="URL",
        download_url="http://example.com/extra.csv",
        format=FileFormat(title="Extra", extension="CSV"),
    )
    metadata = distribution.create_or_reuse_metadata_instance_and_assign_version(version.pk)
    Metadata.objects.filter(pk=metadata.pk).update(source="http://example.com/extra.csv")
    distribution.metadata_version = version
    distribution.save(update_fields=["metadata_version"])
    VersionElement.objects.filter(version=version, uuid=metadata.uuid).delete()  # the write adds the row (35-1-11)
    assert not _rows(version).exists()

    doc = as_lt(render_manifest(version))

    [path] = list(doc["resource"])
    assert path == f"{_name('res-fallback')}/extra"
    assert doc["resource"][path]["given"]["id"] == metadata.uuid
    assert doc["resource"][path]["given"]["source"] == "http://example.com/extra.csv"


@pytest.mark.django_db
def test_the_index_of_a_resource_is_the_index_the_document_gives_it():
    dataset = _dataset(_name("res-index"))
    version = _import(
        dataset,
        _csv(
            _name("res-index"),
            rows=[_resource("r1", title="Pirmas"), *_model("Country"), _resource("r2"), *_model("Place")],
        ),
    )

    doc = as_lt(render_manifest(version))

    for name in ("r1", "r2"):
        [path] = [key for key in doc["resource"] if key.endswith(f"/{name}")]
        [row] = [row for row in _rows(version) if row.current.name == name]
        assert row.index == doc["resource"][path]["index"]
    stored = [row.index for row in VersionElement.objects.filter(version=version, current_id__isnull=False)]
    own = [index for index in stored if index is not None]
    assert len(set(own)) == len(own)


@pytest.mark.django_db
def test_a_dataset_under_a_uapi_service_renders_no_implicit_resource_line():
    service = _uapi_service()
    child = _dataset(_name("uapi-child"), parent=service)
    DatasetDistributionFactory(
        dataset=child,
        type="URL",
        download_url="https://get.data.gov.lt/x/:ns",
        format=FileFormat(title="Saugykla", extension="UAPI"),
    )

    version = _import(child, _csv(_name("uapi-child"), rows=[*_model("Country")]))

    doc = as_lt(render_manifest(version))
    assert "resource" not in doc
    assert len(doc["model"]) == 1
    assert not _rows(version).exists()
    assert not _metas(version)


@pytest.mark.django_db
def test_backfill_gives_the_row_its_content_and_a_unique_index(no_name_indexes):
    dataset = _dataset(_name("res-backfill"))
    version = _import(
        dataset,
        _csv(
            _name("res-backfill"),
            rows=[
                _resource("r1", title="Res", description="Aprašymas", access="open"),
                _resource("r2", prepare="http(body: xml)"),
            ],
        ),
    )

    def content(row: VersionElement) -> tuple:
        element = row.current
        return (
            element.name,
            element.uri,
            element.type,
            element.ref,
            element.source,
            element.prepare,
            element.level_given,
            element.access,
            _translations(element),
        )

    imported = {row.uuid: content(row) for row in _rows(version)}
    assert len(imported) == 2
    _forget()

    backfill.backfill_distributions(django_apps, None)

    rows = list(_rows(version))
    assert {row.uuid: content(row) for row in rows} == imported
    assert all((row.previous_id, row.kind, row.origin_id) == (None, "MINOR", version.pk) for row in rows)
    own = list(VersionElement.objects.filter(version=version, current_id__isnull=False).exclude(index=None))
    assert len({row.index for row in own}) == len(own)


@pytest.mark.django_db
def test_backfill_shares_one_variation_between_versions_with_the_same_content():
    """Two drafts of one file, with the same uuids (the file's `id` cells), have the same variation."""
    dataset = _dataset(_name("res-shared-version"))
    csv = _csv(_name("res-shared-version"), rows=[_resource("r1", id=RES_ID, title="Pavadinimas")])
    version = _import(dataset, csv)
    _released(version)
    second = create_draft(dataset, version)
    _import(dataset, csv, second)
    _forget()

    backfill.backfill_distributions(django_apps, None)

    first_row, second_row = (_rows(v).get() for v in (version, second))
    assert first_row.current_id == second_row.current_id
    assert DistributionElement.objects.count() == 1


@pytest.mark.django_db
def test_backfill_gives_no_row_to_a_metadata_row_whose_distribution_is_gone():
    dataset = _dataset(_name("res-orphan-backfill"))
    version = _import(dataset, _csv(_name("res-orphan-backfill"), rows=[_resource("r1")]))
    _forget()
    DatasetDistribution.objects.filter(pk=_metas(version)[0].object_id, metadata_version=version).delete()

    backfill.backfill_distributions(django_apps, None)

    assert not _rows(version).exists()


def test_the_element_holds_no_owner_link_and_the_legacy_fk_is_nullable():
    """The dataset is `Version.object` through `VersionElement.version`; the legacy FK stays on the legacy table."""
    names = {field.name for field in DistributionElement._meta.get_fields()}
    assert "dataset" not in names
    assert "version" not in names
    assert DatasetDistribution._meta.get_field("dataset").null


def _with_model(dataset_name: str, *layout: tuple[str, str]) -> str:
    """A structure of resources, each with the model it holds: `layout` is (resource, model) in row order."""
    rows: list[dict] = []
    for resource, model in layout:
        rows.append(_resource(resource))
        if model:
            rows.extend(_model(model))
    return _csv(_name(dataset_name), rows=rows)


def _distribution_by_url(dataset: Dataset, name: str) -> DatasetDistribution:
    """The legacy distribution of resource `name` (its version is read from the row, a released one has none)."""
    return DatasetDistribution.objects.get(dataset=dataset, download_url=f"http://example.com/{name}.csv")


@pytest.mark.django_db
def test_a_model_moved_to_another_resource_releases_the_old_one_when_it_has_no_models():
    dataset = _dataset(_name("res-move"))
    version = _import(dataset, _with_model("res-move", ("r1", "M"), ("r2", "")))

    _import(dataset, _with_model("res-move", ("r1", ""), ("r2", "M")), version)

    assert _distribution_by_url(dataset, "r1").metadata_version is None
    assert Model.objects.get(dataset=dataset, metadata_version=version).distribution.download_url.endswith("/r2.csv")
    assert _rows(version).count() == 2


@pytest.mark.django_db
def test_a_model_moved_away_keeps_its_resource_while_another_model_is_on_it():
    dataset = _dataset(_name("res-move-keep"))
    version = _import(dataset, _with_model("res-move-keep", ("r1", "M"), ("r1", "N"), ("r2", "")))

    _import(dataset, _with_model("res-move-keep", ("r1", "N"), ("r2", "M")), version)

    assert _distribution_by_url(dataset, "r1").metadata_version == version


@pytest.mark.django_db
def test_a_resource_is_not_released_by_the_first_import_of_a_new_draft():
    dataset = _dataset(_name("res-move-draft"))
    version = _import(dataset, _with_model("res-move-draft", ("r1", "M"), ("r2", "")))
    _released(version)

    second = _import(dataset, _with_model("res-move-draft", ("r1", ""), ("r2", "M")))

    assert second.pk != version.pk
    first_draft_row = DatasetDistribution.objects.get(
        dataset=dataset, download_url="http://example.com/r1.csv", metadata_version=second
    )
    assert first_draft_row.metadata_version == second


@pytest.mark.django_db
@pytest.mark.parametrize(
    "layout",
    [(("r1", ""), ("r2", "M")), (("r2", "M"), ("r1", ""))],
    ids=["old-resource-first", "old-resource-last"],
)
def test_the_release_does_not_depend_on_the_resource_order(layout):
    dataset = _dataset(_name("res-move-order"))
    version = _import(dataset, _with_model("res-move-order", ("r1", "M"), ("r2", "")))

    _import(dataset, _with_model("res-move-order", *layout), version)

    assert _distribution_by_url(dataset, "r1").metadata_version is None
    assert _distribution_by_url(dataset, "r2").metadata_version == version


@pytest.mark.django_db
def test_a_model_is_not_moved_onto_a_uapi_distribution():
    dataset = _dataset(_name("res-move-uapi"))
    version = _import(dataset, _with_model("res-move-uapi", ("r1", "M"), ("r2", "")))
    DatasetDistribution.objects.filter(pk=_distribution_by_url(dataset, "r2").pk).update(
        format=create_or_get_uapi_format()
    )

    with pytest.raises(ValidationError):
        _import(dataset, _with_model("res-move-uapi", ("r1", ""), ("r2", "M")), version)


def _distribution_in(dataset: Dataset, version: Version, name: str) -> DatasetDistribution:
    """A distribution of the draft `version` with its resource row, as the model write leaves it (35-1-11)."""
    row = add_distribution_element(version, name)
    return DatasetDistributionFactory(dataset=dataset, name=name, element_uuid=row.uuid, metadata_version=version)


@pytest.mark.django_db
def test_a_distribution_written_by_a_model_gets_its_row_and_root_element_with_its_values():
    dataset = _dataset(_name("res-created"))
    version = create_draft(dataset)
    distribution = DatasetDistributionFactory(
        dataset=dataset, name="created", title="Pavadinimas", description="Aprašymas", access=Metadata.PUBLIC, level=2
    )

    metadata = distribution.create_or_reuse_metadata_instance_and_assign_version(version.pk)

    [row] = _rows(version)
    assert row.uuid == metadata.uuid
    assert row.name == "created"
    element = row.current
    assert (element.name, element.access, element.level_given) == ("created", "public", 2)
    assert _translations(element) == {"title": {"lt": "Pavadinimas"}, "description": {"lt": "Aprašymas"}}


@pytest.mark.django_db
def test_a_distribution_written_again_edits_its_row_and_keeps_one():
    dataset = _dataset(_name("res-created-again"))
    version = create_draft(dataset)
    distribution = DatasetDistributionFactory(dataset=dataset, name="again", title="Senas", access=Metadata.PUBLIC)
    distribution.create_or_reuse_metadata_instance_and_assign_version(version.pk)
    distribution.set_current_language("lt")
    distribution.title = "Naujas"
    distribution.save()

    distribution.create_or_reuse_metadata_instance_and_assign_version(version.pk)

    [row] = _rows(version)
    assert _translations(row.current)["title"] == {"lt": "Naujas"}


@pytest.mark.django_db
def test_a_distribution_with_no_models_loses_its_row_when_it_is_deleted():
    dataset = _dataset(_name("res-deleted"))
    version = create_draft(dataset)
    distribution = _distribution_in(dataset, version, "gone")
    assert _rows(version).count() == 1

    distribution.delete_resource_metadata_if_has_no_models()

    assert _rows(version).count() == 0


@pytest.mark.django_db
def test_a_released_version_keeps_the_row_of_a_distribution_that_leaves_it():
    dataset = _dataset(_name("res-released"))
    version = create_draft(dataset)
    distribution = _distribution_in(dataset, version, "kept")
    _released(version)

    distribution.delete_resource_metadata_if_has_no_models()

    assert _rows(version).count() == 1


def _rows_named(version: Version, name: str):
    return _rows(version).filter(name=name)


@pytest.mark.django_db
def test_a_name_the_draft_holds_is_refused_and_nothing_is_written():
    dataset = _dataset(_name("res-clash"))
    version = create_draft(dataset)
    add_distribution_element(version, "taken")
    second = DatasetDistributionFactory(dataset=dataset, name="taken")

    with pytest.raises(ValidationError):
        second.create_or_reuse_metadata_instance_and_assign_version(version.pk)

    assert _rows(version).count() == 1
    assert not Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(second), object_id=second.pk
    ).exists()


@pytest.mark.django_db
def test_a_second_blank_name_in_the_draft_is_refused_with_the_blank_message():
    dataset = _dataset(_name("res-blank"))
    version = create_draft(dataset)
    first = DatasetDistributionFactory(dataset=dataset, name="")
    first.create_or_reuse_metadata_instance_and_assign_version(version.pk)
    second = DatasetDistributionFactory(dataset=dataset, name="")

    with pytest.raises(ValidationError) as error:
        second.create_or_reuse_metadata_instance_and_assign_version(version.pk)

    assert error.value.messages == [
        "Šiame projekte jau yra pateiktis be pavadinimo. Pirmiausia suteikite pateiktims pavadinimus."
    ]
    assert _rows(version).count() == 1


@pytest.mark.django_db
def test_the_same_name_in_another_dataset_or_in_a_released_version_is_allowed():
    dataset = _dataset(_name("res-other-draft"))
    released = create_draft(dataset)
    add_distribution_element(released, "gone-later")
    _released(released)
    other = _dataset(_name("res-other-draft-b"))
    add_distribution_element(create_draft(other), "shared")
    draft = create_draft(dataset)
    distribution = DatasetDistributionFactory(dataset=dataset, name="shared")
    later = DatasetDistributionFactory(dataset=dataset, name="gone-later")

    distribution.create_or_reuse_metadata_instance_and_assign_version(draft.pk)
    later.create_or_reuse_metadata_instance_and_assign_version(released.pk)

    assert _rows_named(draft, "shared").count() == 1


@pytest.mark.django_db
def test_a_distribution_written_again_is_not_refused_by_its_own_row():
    dataset = _dataset(_name("res-again"))
    version = create_draft(dataset)
    distribution = DatasetDistributionFactory(dataset=dataset, name="mine")
    distribution.create_or_reuse_metadata_instance_and_assign_version(version.pk)

    distribution.create_or_reuse_metadata_instance_and_assign_version(version.pk)

    assert _rows_named(version, "mine").count() == 1


@pytest.mark.django_db
def test_a_model_takes_back_a_distribution_the_draft_deleted_and_keeps_its_uuid():
    """A deleted row of the draft is restored with the uuid, at the end index of the draft (spec 6.3, D-050)."""
    dataset = _dataset(_name("res-restore"))
    version = create_draft(dataset)
    distribution = DatasetDistributionFactory(
        dataset=dataset, name="back", title="Grįžta", description="Aprašymas", access=Metadata.PUBLIC, level=1
    )
    metadata = distribution.create_or_reuse_metadata_instance_and_assign_version(version.pk)
    _released(version)
    draft = create_draft(dataset)
    delete_element(draft, metadata.uuid)
    other = add_distribution_element(draft, "other")
    VersionElement.objects.filter(version=draft, uuid=other.uuid).update(index=5)

    distribution.create_or_reuse_metadata_instance_and_assign_version(draft.pk)

    row = VersionElement.objects.get(version=draft, uuid=metadata.uuid)
    assert row.current_id is not None
    assert row.index == 6
    assert row.kind is None
    assert row.origin_id == version.pk
    assert (row.current.name, row.current.access, row.current.level_given) == ("back", "public", 1)
    assert _translations(row.current) == {"title": {"lt": "Grįžta"}, "description": {"lt": "Aprašymas"}}
    indexes = list(_rows(draft).values_list("index", flat=True))
    assert len(indexes) == len(set(indexes))
    assert Metadata.objects.filter(uuid=metadata.uuid, metadata_version=draft).count() == 1
