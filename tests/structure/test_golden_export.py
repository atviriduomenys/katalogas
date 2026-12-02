"""
Golden tests for the CSV export (`datasets_to_tabular`).

Each valid fixture CSV in `golden/` is imported, exported, and compared byte for byte with
`golden/<name>.export.csv`. Set `UPDATE_GOLDEN=1` to rewrite the golden files, and review the diff.

Invalid fixtures (`invalid_*.csv`) must be reported as structure import errors.

The model and property rows of the oracle are read from the element rows. `_metadata_*` below is the oracle as it read
the model and property `Metadata` rows before that (task 35-1-16b). It is a reference for the comparison tests only.
"""

import csv
import io
import logging
import os
import random
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db.models import Prefetch, QuerySet
from django.utils.translation import get_language
from factory.django import FileField
from faker import Faker

from vitrina.cms.factories import FilerFileFactory
from vitrina.comments.models import Comment
from vitrina.datasets.factories import DatasetFactory, DatasetStructureFactory
from vitrina.datasets.models import Dataset
from vitrina.orgs.factories import OrganizationFactory
from vitrina.resources.factories import DatasetDistributionFactory, FileFormat
from vitrina.resources.models import DatasetDistribution
from vitrina.structure import spinta as spinta_adapter
from tests.structure.helpers import restore_legacy_metadata
from vitrina.structure.helpers import get_type_repr
from vitrina.structure.models import (
    Base,
    DatasetHeader,
    DistributionElement,
    Enum,
    EnumItem,
    Metadata,
    Model,
    Param,
    ParamItem,
    Property,
    PropertyList,
    Version,
    VersionElement,
    VersionStatus,
)
from vitrina.structure.services import (
    DATASET,
    _base_to_tabular,
    _comments_to_tabular,
    _dataset_header_row,
    _end_marker,
    _get_access,
    _get_title,
    _get_visibility,
    _prefixes_to_tabular,
    _resource_to_tabular,
    _scopes_to_tabular,
    _to_relative_model_name,
    add_element,
    create_structure_objects,
    datasets_to_tabular,
    to_row,
)

GOLDEN_DIR = Path(__file__).parent / "golden"
GOLDEN_WHITELIST = ["datasets/gov/golden/"]
logger = logging.getLogger(__name__)


def _meta_of(obj, rows: QuerySet[Metadata]) -> QuerySet[Metadata]:
    """The rows of `rows` that belong to `obj`, as the removed `GenericRelation` gave them (D-080)."""
    return rows.filter(content_type=ContentType.objects.get_for_model(obj), object_id=obj.pk)


def _order_key(meta: Metadata | None) -> tuple[bool, int]:
    """Sorts by `Metadata.order` as the oracle's `order_by` did: NULL last."""
    return (meta is None or meta.order is None, (meta.order or 0) if meta else 0)


@pytest.fixture(autouse=True)
def _seeded_uuids(monkeypatch):
    """Imported rows without an id get a uuid4; seed it so exported ids are byte-stable.

    The open root draft is made by DatasetFactory, whose metadata id is a Faker uuid, so Faker is seeded too.
    """
    rng = random.Random(0)
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=rng.getrandbits(128), version=4))
    Faker.seed(0)


def _read_fixture(name: str) -> str:
    return (GOLDEN_DIR / f"{name}.csv").read_text(encoding="utf-8")


def _create_structure(name: str, dataset_name: str, title: str, description: str, version=None):
    """Import a fixture CSV as a dataset structure. Returns the structure and its version."""
    organization = OrganizationFactory(whitelisted_names=GOLDEN_WHITELIST)
    # The file is made first: the seeded uuids of the fixtures follow this order.
    file = FilerFileFactory(file=FileField(filename=f"{name}.csv", data=_read_fixture(name)))
    dataset = DatasetFactory(organization=organization, metadata=dataset_name, title=title, description=description)
    # The factory's header row has no element row. Give it one, as the import of a version has (spec 6.2, D-018).
    header = Metadata.objects.get(dataset=dataset)
    add_element(header.metadata_version, DatasetHeader, {"name": header.name}, element_uuid=header.uuid)
    structure = DatasetStructureFactory(file=file, dataset=dataset)
    structure.dataset.current_structure = structure
    structure.dataset.save()
    version = create_structure_objects(structure, version)
    return structure, version


def _import(name: str, dataset_name: str, title: str, description: str, version=None):
    """Import a valid fixture CSV as a dataset. Returns the dataset and its version."""
    structure, version = _create_structure(name, dataset_name, title, description, version)
    assert _structure_errors() == []
    return structure.dataset, version


def _structure_errors() -> list[str]:
    return list(Comment.objects.filter(type=Comment.STRUCTURE_ERROR).values_list("body", flat=True))


def _export(dataset, version) -> str:
    """The table render, which is the oracle for the Manifest (6.8). It is not the export of the app."""
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=DATASET)
    writer.writeheader()
    for row in datasets_to_tabular(dataset, version=version):
        writer.writerow({column: row[column] for column in DATASET})
    return stream.getvalue()


def _assert_golden(actual: str, name: str) -> None:
    path = GOLDEN_DIR / f"{name}.export.csv"
    if os.environ.get("UPDATE_GOLDEN") == "1":
        path.write_bytes(actual.encode("utf-8"))
    expected = path.read_bytes().decode("utf-8")
    assert actual == expected


@pytest.mark.django_db
def test_golden_export__models_properties_enums():
    dataset, version = _import("models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description")
    _assert_golden(_export(dataset, version), "models_properties_enums")


@pytest.mark.django_db
def test_golden_export__base_model():
    dataset, version = _import("base_model", "datasets/gov/golden/base", "Base", "Base description")
    _assert_golden(_export(dataset, version), "base_model")


@pytest.mark.django_db
def test_golden_export__prepare_and_comment():
    dataset, version = _import("prepare_and_comment", "datasets/gov/golden/prepare", "Prepare", "Prepare description")
    _assert_golden(_export(dataset, version), "prepare_and_comment")


@pytest.mark.django_db
def test_golden_export__dotted_properties():
    dataset, version = _import("dotted_properties", "datasets/gov/golden/dotted", "Dotted", "Dotted description")
    _assert_golden(_export(dataset, version), "dotted_properties")


@pytest.mark.django_db
def test_golden_export__uapi_data_service():
    dataset, version = _import("uapi_data_service", "datasets/gov/golden/service", "Service", "Service description")
    DatasetDistributionFactory(
        dataset=dataset,
        type="URL",
        download_url="https://example.com/api/v1/get-data/",
        format=FileFormat(title="Saugykla", extension="UAPI"),
    )
    _assert_golden(_export(dataset, version), "uapi_data_service")


@pytest.mark.django_db
def test_golden_export__resource_params():
    dataset, version = _import("resource_params", "datasets/gov/golden/params", "Params", "Params description")
    _assert_golden(_export(dataset, version), "resource_params")


@pytest.mark.django_db
def test_golden_export__cross_dataset_reference():
    _, provider_version = _import(
        "cross_dataset_provider", "datasets/gov/golden/provider", "Provider", "Provider description"
    )
    # The reference target is in a released version of its dataset (spec 6.4, D-025).
    Version.objects.filter(pk=provider_version.pk).update(draft=False, major=1, minor=0, patch=0)
    consumer, consumer_version = _import(
        "cross_dataset_consumer", "datasets/gov/golden/consumer", "Consumer", "Consumer description"
    )
    _assert_golden(_export(consumer, consumer_version), "cross_dataset_consumer")


@pytest.mark.django_db
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="katalogas rejects [] in property names; spinta importer accepts them",
)
def test_golden_import__array_property_names():
    _create_structure("array_property", "datasets/gov/golden/array_property", "Array", "Array description")
    assert _structure_errors() == []


INVALID_FIXTURES = [
    ("invalid_missing_base", ["Nepavyko susieti bazinio modelio"]),
    ("invalid_unresolved_ref", ["Nepavyko susieti savybės „customer“"]),
    pytest.param(
        "invalid_missing_ref",
        ["owner"],
        marks=pytest.mark.xfail(strict=True, reason="ref property without target is imported silently"),
    ),
    pytest.param(
        "invalid_unknown_type",
        ["integr"],
        marks=pytest.mark.xfail(strict=True, reason="unknown property type is imported silently"),
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "expected"), INVALID_FIXTURES)
def test_golden_import__invalid_fixture_reports_errors(name, expected):
    _create_structure(name, f"datasets/gov/golden/{name}", name, f"{name} description")
    errors = _structure_errors()
    for fragment in expected:
        assert any(fragment in error for error in errors), errors


# The Metadata reference of the oracle (test only, task 35-1-16b).


def _metadata_datasets_to_tabular(
    dataset: Dataset, version: Version | None = None, language: str | None = None
) -> Generator:
    """The table of `dataset` in `language`, the UI language by default (the oracle of the Manifest, spec 6.8)."""
    if dataset.current_structure:
        yield from _prefixes_to_tabular(dataset.current_structure, separator=True, version=version)
    dependent_models = dataset.get_dependent_models(version=version)
    if dependent_models:
        yield from _metadata_dependent_models_to_tabular(dependent_models, language)
    yield from _metadata_dataset_to_tabular(dataset, separator=True, version=version, language=language)


def _metadata_legacy_model_pks(dependent_models: list) -> dict[tuple[int, str], int]:
    """The legacy `Model` pk of each dependent model, by (version, element uuid): the export's legacy row (task 36)."""
    keys = {(dep["child_version_id"], dep["child_element_uuid"]) for dep in dependent_models}
    if not keys:
        return {}
    rows = Metadata.objects.filter(
        content_type=ContentType.objects.get_for_model(Model),
        metadata_version_id__in={version_id for version_id, _ in keys},
        uuid__in={uuid_ for _, uuid_ in keys},
    ).values_list("metadata_version_id", "uuid", "object_id")
    return {(version_id, uuid_): object_id for version_id, uuid_, object_id in rows if (version_id, uuid_) in keys}


def _metadata_dependent_models_to_tabular(dependent_models: list, language: str | None = None) -> Generator:
    """
    Render dependent (child) models in tabular format.
    """
    if not dependent_models:
        return

    child_model_ids = set(_metadata_legacy_model_pks(dependent_models).values())
    models = (
        Model.objects.filter(pk__in=child_model_ids)
        .select_related("dataset", "metadata_version", "base")
        .prefetch_related("property_list__property", "base")
    )

    def _pick_metadata(meta_qs: QuerySet[Metadata], version: Version | None) -> Metadata | None:
        if version is None:
            return meta_qs.first()
        return meta_qs.filter(metadata_version=version).first()

    models_by_dataset: dict[int, dict] = {}
    dependent_model_ids: set[int] = set()
    for model in models:
        meta = _pick_metadata(_meta_of(model, Metadata.objects.all()), model.metadata_version)
        if not meta:
            logger.warning(
                "Missing metadata for dependent model (model_id=%s, dataset_id=%s, metadata_version_id=%s).",
                model.id,
                model.dataset_id,
                model.metadata_version_id,
            )
            continue
        dependent_model_ids.add(model.id)

        dataset = model.dataset
        dataset_meta = _dataset_header_row(dataset, model.metadata_version)
        dataset_name = dataset_meta.current.name if dataset_meta else ""
        if (
            dataset_meta
            and model.metadata_version
            and model.metadata_version.status != VersionStatus.DRAFT
            and model.metadata_version.major is not None
        ):
            dataset_name = f"{dataset_meta.current.name}/{model.metadata_version.major}"

        prop_names = set()
        prop_list_qs = model.property_list.all()
        if model.metadata_version is not None:
            prop_list_qs = prop_list_qs.filter(metadata_version=model.metadata_version)

        for prop_list_item in prop_list_qs:
            prop_meta_qs = _meta_of(prop_list_item.property, Metadata.objects.all())
            if model.metadata_version is not None:
                prop_meta_qs = prop_meta_qs.filter(metadata_version=model.metadata_version)
            if prop_meta := prop_meta_qs.first():
                prop_names.add(prop_meta.name)

        dataset_bucket = models_by_dataset.setdefault(
            dataset.id,
            {
                "dataset": dataset,
                "dataset_meta": dataset_meta,
                "dataset_name": dataset_name,
                "models": [],
            },
        )
        if dataset_bucket["dataset_meta"] is None and dataset_meta is not None:
            dataset_bucket["dataset_meta"] = dataset_meta
            dataset_bucket["dataset_name"] = dataset_name

        dataset_bucket["models"].append(
            {
                "model": model,
                "meta": meta,
                "prop_names": prop_names,
            }
        )

    def _dataset_sort_key(entry: dict) -> str:
        dataset_name = entry["dataset_name"] or entry["dataset"].name or ""
        return dataset_name

    def _model_sort_key(entry: dict) -> tuple[int, str]:
        meta = entry["meta"]
        order = meta.order if meta.order is not None else 0
        return (order, meta.name)

    def _parse_ref_keys(ref_value: str | None) -> list[str]:
        if not ref_value:
            return []
        return [key.strip() for key in ref_value.split(",") if key.strip()]

    def _yield_pk_properties(target_model: Model, target_meta: Metadata, version: Version | None) -> Generator:
        prop_filter = {"model": target_model, "given": True}
        if version is not None:
            prop_filter["metadata_version"] = version
        pk_props = Property.objects.filter(**prop_filter)
        pk_prop_meta_by_name = {}
        for prop in pk_props:
            prop_meta_qs = _meta_of(prop, Metadata.objects.all())
            if version is not None:
                prop_meta_qs = prop_meta_qs.filter(metadata_version=version)
            if prop_meta := prop_meta_qs.first():
                pk_prop_meta_by_name[prop_meta.name] = (prop, prop_meta)

        for ref_key in _parse_ref_keys(target_meta.ref):
            if ref_key in pk_prop_meta_by_name:
                prop, prop_meta = pk_prop_meta_by_name[ref_key]
                yield to_row(
                    DATASET,
                    {
                        "id": prop_meta.uuid,
                        "property": prop_meta.name,
                        "type": get_type_repr(prop_meta),
                        "level": prop_meta.level_given,
                        "access": _get_access(prop_meta.access),
                        "uri": prop_meta.uri,
                        "title": prop_meta.title,
                        "description": prop_meta.description,
                        "source": prop_meta.source,
                        "prepare": spinta_adapter.canonical_expression(prop_meta.prepare),
                        "ref": _metadata_prop_ref_to_tabular(prop, prop_meta),
                        "status": _get_title(prop_meta.status),
                        "visibility": _get_visibility(prop_meta.visibility),
                        "eli": prop_meta.eli,
                        "count": prop_meta.count,
                    },
                )

    sorted_datasets = sorted(models_by_dataset.values(), key=_dataset_sort_key)
    for dataset_index, dataset_entry in enumerate(sorted_datasets):
        dataset = dataset_entry["dataset"]
        dataset_meta = dataset_entry["dataset_meta"]

        if dataset_meta:
            if lang := language or get_language():
                dataset.set_current_language(lang)
            yield to_row(
                DATASET,
                {
                    "id": dataset_meta.uuid,
                    "dataset": dataset_entry["dataset_name"],
                    "level": dataset_meta.current.level,
                    "access": dataset_meta.current.access,
                    "title": dataset.title,
                    "description": dataset.description,
                },
            )

        rendered_model_ids: set[int] = set()
        base_models: list[dict] = []
        for model_entry in dataset_entry["models"]:
            base = model_entry["model"].base.model if model_entry["model"].base else None
            if base and base.id not in dependent_model_ids:
                base_meta = _pick_metadata(base.metadata.all(), base.metadata_version)
                if base_meta:
                    base_models.append(
                        {
                            "model": base,
                            "meta": base_meta,
                            "prop_names": set(),
                        }
                    )

        for base_entry in sorted(base_models, key=_model_sort_key):
            base_model = base_entry["model"]
            base_meta = base_entry["meta"]
            if base_model.id in rendered_model_ids:
                continue
            yield to_row(
                DATASET,
                {
                    "id": base_meta.uuid,
                    "model": _to_relative_model_name(base_meta.name, dataset),
                    "level": base_meta.level_given,
                    "access": _get_access(base_meta.access),
                    "title": base_meta.title,
                    "description": base_meta.description,
                    "uri": base_meta.uri,
                    "source": base_meta.source,
                    "status": _get_title(base_meta.status),
                    "visibility": _get_visibility(base_meta.visibility),
                    "count": base_meta.count,
                    "eli": base_meta.eli,
                    "prepare": spinta_adapter.canonical_expression(base_meta.prepare),
                    "ref": base_meta.ref or "",
                },
            )
            yield from _yield_pk_properties(base_model, base_meta, base_model.metadata_version)
            rendered_model_ids.add(base_model.id)

        current_base_key: tuple[int, int | None] | None = None
        for model_entry in sorted(dataset_entry["models"], key=_model_sort_key):
            model = model_entry["model"]
            meta = model_entry["meta"]
            if model.id in rendered_model_ids:
                continue
            next_base_key = None
            if model.base:
                base_version_id = model.metadata_version_id or model.base.metadata_version_id
                next_base_key = (model.base.id, base_version_id)
            if next_base_key != current_base_key:
                if current_base_key is not None:
                    yield from _end_marker("base")
                if model.base:
                    base_version = model.metadata_version or model.base.metadata_version
                    yield from _base_to_tabular(model.base, version=base_version, model_uuid=model.element_uuid)
                current_base_key = next_base_key
            yield to_row(
                DATASET,
                {
                    "id": meta.uuid,
                    "model": _to_relative_model_name(meta.name, dataset),
                    "level": meta.level_given,
                    "access": _get_access(meta.access),
                    "title": meta.title,
                    "description": meta.description,
                    "uri": meta.uri,
                    "source": meta.source,
                    "status": _get_title(meta.status),
                    "visibility": _get_visibility(meta.visibility),
                    "count": meta.count,
                    "eli": meta.eli,
                    "prepare": spinta_adapter.canonical_expression(meta.prepare),
                    "ref": meta.ref or "",
                },
            )
            yield from _yield_pk_properties(model, meta, model.metadata_version)
        if current_base_key is not None and dataset_index < len(sorted_datasets) - 1:
            yield from _end_marker("base")


def _metadata_dataset_to_tabular(
    dataset: Dataset, separator: bool = False, version: Version | None = None, language: str | None = None
) -> Generator:
    if lang := language or get_language():
        dataset.set_current_language(lang)
    # The header row, not `Metadata`, holds the dataset row (spec 6.9): the import stops writing the `Metadata` row.
    if header_row := _dataset_header_row(dataset, version or dataset.latest_version()):
        header = header_row.current
        dataset_name = header.name
        if version is not None and version.status != VersionStatus.DRAFT and version.major is not None:
            dataset_name = f"{header.name}/{version.major}"
        yield to_row(
            DATASET,
            {
                "id": header_row.uuid,
                "dataset": dataset_name,
                "level": header.level,
                "access": header.access,
                "title": dataset.title,
                "description": dataset.description,
            },
        )
    yield from _prefixes_to_tabular(dataset, separator=separator, version=version)
    yield from _metadata_enums_to_tabular(dataset, separator=separator, version=version)
    yield from _metadata_params_to_tabular(dataset, separator=separator, version=version)
    yield from _metadata_dataset_resources_to_tabular(dataset, version=version, language=language)
    yield from _metadata_models_to_tabular(dataset, separator=separator, version=version, language=language)


def _metadata_dataset_resources_to_tabular(
    dataset: Dataset, version: Version | None = None, language: str | None = None
) -> Generator:
    distribution_filter = {"dataset": dataset, "model__isnull": True}
    model_filter = {"dataset": dataset, "distribution__isnull": False}
    if version is not None:
        distribution_filter["metadata_version"] = version
        model_filter["pk__in"] = Metadata.objects.filter(
            content_type=ContentType.objects.get_for_model(Model), metadata_version=version
        ).values("object_id")
    # The resources in the element index order, as the oracle reads them (the import writes no `Metadata` order, D-078).
    index = {
        row.uuid: row.index
        for row in VersionElement.objects.filter(
            version=version, element_type=ContentType.objects.get_for_model(DistributionElement)
        )
    }
    distributions = sorted(
        DatasetDistribution.objects.filter(**distribution_filter),
        key=lambda distribution: index.get(distribution.element_uuid, float("inf")),
    )
    distributions_with_models = set(Model.objects.filter(**model_filter).values_list("distribution_id", flat=True))
    for distribution in distributions:
        if distribution.element_uuid in index and distribution.pk not in distributions_with_models:
            yield from _resource_to_tabular(distribution, version=version, language=language)


def _metadata_models_to_tabular(
    dataset: Dataset, separator: bool = False, version: Version | None = None, language: str | None = None
) -> Generator:
    model_filter = {"dataset": dataset}
    model_metadata_filter = {}
    property_list_filter = {}
    metadata_queryset = Metadata.objects.all()
    property_metadata_queryset = Metadata.objects.all()

    if version is not None:
        model_filter["metadata_version"] = version
        model_metadata_filter["metadata_version"] = version
        property_list_filter["metadata_version"] = version
        metadata_queryset = metadata_queryset.filter(metadata_version=version)
        property_metadata_queryset = property_metadata_queryset.filter(metadata_version=version)

    property_list_queryset = PropertyList.objects.filter(**property_list_filter).select_related("property")

    dataset_models = sorted(
        Model.objects.filter(**model_filter)
        .select_related("distribution", "base")
        .prefetch_related(Prefetch("property_list", queryset=property_list_queryset)),
        key=lambda model: _order_key(_meta_of(model, metadata_queryset).order_by("order").first()),
    )

    resource = None
    base = None
    for model in dataset_models:
        if model.distribution != resource:
            if resource:
                yield from _end_marker("resource")
            if model.distribution:
                yield from _resource_to_tabular(model.distribution, version=version, language=language)
            resource = model.distribution

        if model.base and not base:
            yield from _base_to_tabular(model.base, version=version, model_uuid=model.element_uuid)
            base = model.base
        elif not model.base and base:
            yield from _end_marker("base")
            base = None

        if meta := _meta_of(model, metadata_queryset).order_by("order").first():
            prop_names = set()
            for prop_list_item in model.property_list.all():
                if prop_meta := _meta_of(prop_list_item.property, property_metadata_queryset).first():
                    prop_names.add(prop_meta.name)
            yield to_row(
                DATASET,
                {
                    "id": meta.uuid,
                    "model": _to_relative_model_name(meta.name, dataset),
                    "level": meta.level_given,
                    "access": _get_access(meta.access),
                    "title": meta.title,
                    "description": meta.description,
                    "uri": meta.uri,
                    "source": meta.source,
                    "status": _get_title(meta.status),
                    "visibility": _get_visibility(meta.visibility),
                    "count": meta.count,
                    "eli": meta.eli,
                    "prepare": spinta_adapter.canonical_expression(meta.prepare),
                    "ref": ", ".join(sorted(prop_names)) if prop_names else (meta.ref or ""),
                },
            )

            yield from _comments_to_tabular(model)
            yield from _metadata_params_to_tabular(model, version=version)
            yield from _scopes_to_tabular(model, version=version)
            yield from _metadata_properties_to_tabular(model, version=version)
            if separator:
                yield to_row(DATASET, {})


def _metadata_properties_to_tabular(model: Model, version: Version | None = None) -> Generator:
    prop_filter = {"model": model, "given": True}
    property_metadata_queryset = Metadata.objects.all()

    if version is not None:
        prop_filter["metadata_version"] = version
        property_metadata_queryset = property_metadata_queryset.filter(metadata_version=version)

    props_list = sorted(
        Property.objects.filter(**prop_filter),
        key=lambda prop: (_order_key(_meta_of(prop, property_metadata_queryset).order_by("order").first()), prop.pk),
    )
    for prop in props_list:
        if meta := _meta_of(prop, property_metadata_queryset).order_by("order").first():
            yield to_row(
                DATASET,
                {
                    "id": meta.uuid,
                    "property": meta.name,
                    "type": get_type_repr(meta),
                    "level": meta.level_given,
                    "access": _get_access(meta.access),
                    "uri": meta.uri,
                    "title": meta.title,
                    "description": meta.description,
                    "source": meta.source,
                    "prepare": spinta_adapter.canonical_expression(meta.prepare),
                    "ref": _metadata_prop_ref_to_tabular(prop, meta),
                    "status": _get_title(meta.status),
                    "visibility": _get_visibility(meta.visibility),
                    "eli": meta.eli,
                    "count": meta.count,
                },
            )

            yield from _comments_to_tabular(prop)
            yield from _metadata_enums_to_tabular(prop, version=version)


def _metadata_enums_to_tabular(obj, separator: bool = False, version: Version | None = None) -> Generator:
    """The enum rows of `obj` as the oracle read them from the item `Metadata` rows (before 35-1-17 unit 01)."""
    ct = ContentType.objects.get_for_model(obj)
    enum_filter = {"content_type": ct, "object_id": obj.pk}
    metadata_queryset = Metadata.objects.all()
    enum_item_filter = {}

    if version is not None:
        enum_filter["metadata_version"] = version
        metadata_queryset = metadata_queryset.filter(metadata_version=version)
        enum_item_filter["metadata_version"] = version

    enum_item_queryset = EnumItem.objects.filter(**enum_item_filter)
    enums = Enum.objects.filter(**enum_filter).prefetch_related(Prefetch("enumitem_set", queryset=enum_item_queryset))
    for enum in enums:
        first = True
        for item in list(enum.enumitem_set.all()):
            if meta := _meta_of(item, metadata_queryset).order_by("order").first():
                yield to_row(
                    DATASET,
                    {
                        "id": meta.uuid,
                        "type": "enum" if first else "",
                        "ref": enum.name if (first and not isinstance(obj, Property)) else "",
                        "source": meta.source,
                        "prepare": spinta_adapter.canonical_expression(meta.prepare),
                        "level": meta.level_given,
                        "access": _get_access(meta.access),
                        "title": meta.title,
                        "description": meta.description,
                        "status": _get_title(meta.status),
                        "visibility": _get_visibility(meta.visibility),
                        "eli": meta.eli,
                        "count": meta.count,
                    },
                )
                first = False

    if separator and enums:
        yield to_row(DATASET, {})


def _metadata_params_to_tabular(obj, separator: bool = False, version: Version | None = None) -> Generator:
    """The param rows of `obj` as the oracle read them from the item `Metadata` rows (before 35-1-17 unit 02)."""
    ct = ContentType.objects.get_for_model(obj)
    param_filter = {"content_type": ct, "object_id": obj.pk}
    metadata_queryset = Metadata.objects.all()
    param_item_filter = {}

    if version is not None:
        param_filter["metadata_version"] = version
        metadata_queryset = metadata_queryset.filter(metadata_version=version)
        param_item_filter["metadata_version"] = version

    param_item_queryset = ParamItem.objects.filter(**param_item_filter)
    params = Param.objects.filter(**param_filter).prefetch_related(
        Prefetch("paramitem_set", queryset=param_item_queryset)
    )
    for param in params:
        first = True
        for item in list(param.paramitem_set.all()):
            if meta := _meta_of(item, metadata_queryset).order_by("order").first():
                yield to_row(
                    DATASET,
                    {
                        "id": meta.uuid,
                        "type": "param" if first else "",
                        "ref": param.name if first else "",
                        "source": meta.source,
                        "prepare": spinta_adapter.canonical_expression(meta.prepare),
                        "access": _get_access(meta.access),
                        "title": meta.title,
                        "description": meta.description,
                        "status": _get_title(meta.status),
                        "visibility": _get_visibility(meta.visibility),
                        "eli": meta.eli,
                        "count": meta.count,
                    },
                )
                first = False

    if separator and params:
        yield to_row(DATASET, {})


def _metadata_prop_ref_to_tabular(prop: Property, meta: Metadata) -> str:
    ref = meta.ref
    if meta.type == "ref":
        ref_model = _to_relative_model_name(meta.ref, meta.dataset)
        property_pks = prop.property_list.values_list("property_id", flat=True)
        ref_props = Metadata.objects.filter(
            content_type=ContentType.objects.get_for_model(Property), object_id__in=property_pks
        ).values_list("name", flat=True)
        if ref_props:
            ref_props = ", ".join(ref_props)
            ref = f"{ref_model}[{ref_props}]"
        else:
            ref = ref_model
    return ref


def _metadata_export(dataset, version) -> str:
    """The export as the oracle wrote it before 35-1-16b, with the model and property rows from `Metadata`."""
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=DATASET)
    writer.writeheader()
    for row in _metadata_datasets_to_tabular(dataset, version=version):
        writer.writerow({column: row[column] for column in DATASET})
    return stream.getvalue()


def _uapi_service():
    dataset, version = _import("uapi_data_service", "datasets/gov/golden/service", "Service", "Service description")
    DatasetDistributionFactory(
        dataset=dataset,
        type="URL",
        download_url="https://example.com/api/v1/get-data/",
        format=FileFormat(title="Saugykla", extension="UAPI"),
    )
    return dataset, version


def _cross_dataset_consumer():
    _, provider_version = _import(
        "cross_dataset_provider", "datasets/gov/golden/provider", "Provider", "Provider description"
    )
    # The reference target is in a released version of its dataset (spec 6.4, D-025).
    Version.objects.filter(pk=provider_version.pk).update(draft=False, major=1, minor=0, patch=0)
    return _import("cross_dataset_consumer", "datasets/gov/golden/consumer", "Consumer", "Consumer description")


# The golden fixtures with an export file, imported as the golden tests import them.
ORACLE_CASES = {
    "models_properties_enums": lambda: _import(
        "models_properties_enums", "datasets/gov/golden/basic", "Basic", "Basic description"
    ),
    "base_model": lambda: _import("base_model", "datasets/gov/golden/base", "Base", "Base description"),
    "prepare_and_comment": lambda: _import(
        "prepare_and_comment", "datasets/gov/golden/prepare", "Prepare", "Prepare description"
    ),
    "dotted_properties": lambda: _import(
        "dotted_properties", "datasets/gov/golden/dotted", "Dotted", "Dotted description"
    ),
    "uapi_data_service": _uapi_service,
    "resource_params": lambda: _import("resource_params", "datasets/gov/golden/params", "Params", "Params description"),
    "cross_dataset_consumer": _cross_dataset_consumer,
}


def _drop_model_and_property_metadata() -> None:
    """The imports with no model, property, enum item, param item or base `Metadata` row, the state after the stops of 35-1-16
    and 35-1-17."""
    kinds = [
        ContentType.objects.get_for_model(Model),
        ContentType.objects.get_for_model(Property),
        ContentType.objects.get_for_model(EnumItem),
        ContentType.objects.get_for_model(ParamItem),
        ContentType.objects.get_for_model(Base),
    ]
    Metadata.objects.filter(content_type__in=kinds).delete()


@pytest.mark.django_db
@pytest.mark.parametrize("name", list(ORACLE_CASES))
def test_oracle_model_and_property_rows_equal_the_metadata_rows(name):
    dataset, version = ORACLE_CASES[name]()
    export = _export(dataset, version)
    for (
        every_version
    ) in Version.objects.all():  # the import no longer writes them (35-1-16); a reference reads another dataset's
        restore_legacy_metadata(every_version)
    assert export == _metadata_export(dataset, version)


@pytest.mark.django_db
@pytest.mark.parametrize("name", list(ORACLE_CASES))
def test_golden_export__without_model_and_property_metadata(name):
    dataset, version = ORACLE_CASES[name]()
    _drop_model_and_property_metadata()
    _assert_golden(_export(dataset, version), name)
