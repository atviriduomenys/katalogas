"""`build_manifest` with the base and the dependency documents (spec 6.4, 6.5, 6.9; task 19).

These are the probes of the spec (`cycle_probe`, `visibility_probe`, `base_order_probe2`, `one_call_probe`,
`base_shape_probe`), written against the fixtures of this repo. The probes are not in the checkout.
"""

from __future__ import annotations

import pytest
from factory.django import FileField

from tests.structure.test_manifest import _version
from tests.structure.helpers import as_lt, lt_arguments, lt_dependencies
from vitrina.cms.factories import FilerFileFactory
from vitrina.comments.models import Comment
from vitrina.datasets.factories import (
    DatasetFactory,
    DatasetRelationFactory,
    DatasetStructureFactory,
    DCATResourceSubclassFactory,
    RelationFactory,
)
from vitrina.datasets.models import Dataset, DCATResourceSubclass, Relation
from vitrina.orgs.factories import OrganizationFactory
from vitrina.structure import spinta as adapter
from vitrina.structure.manifest import render_manifest
from vitrina.structure.manifest_build import base_arguments, build_manifest, dependency_documents, pinned_versions
from vitrina.structure.models import Manifest, Version
from vitrina.structure.services import add_relation, create_structure_objects, pin_base, pin_relation

HEADER = "id,dataset,resource,base,model,property,type,ref,source,prepare,count,level,status,visibility,access,uri,eli,title,description\n"
PREFIXES = ",,,,,,prefix,dct,,,,,,,,http://purl.org/dc/terms/,,,\n"
GROUP = "datasets/gov/dep/"


def _dataset(name: str, subclass: str = DCATResourceSubclass.DATASET, parent: Dataset | None = None) -> Dataset:
    dataset = DatasetFactory(
        organization=OrganizationFactory(whitelisted_names=[GROUP]),
        metadata=name,
        title=name.rsplit("/", 1)[-1],
        description="",
        subclass=DCATResourceSubclassFactory(name=subclass),
    )
    if parent is not None:
        # Root insertions shift the paths of other roots, so the parent is reloaded before the move.
        dataset.move(Dataset.objects.get(pk=parent.pk), "sorted-child")
        dataset = Dataset.objects.get(pk=dataset.pk)
    return dataset


def _import(dataset: Dataset, csv: str, version: Version | None = None) -> Version:
    """Import `csv` into the draft of `dataset`, or into `version` when it is given (a second import of a file)."""
    structure = DatasetStructureFactory(
        file=FilerFileFactory(file=FileField(filename="file.csv", data=csv)), dataset=dataset
    )
    dataset.current_structure = structure
    dataset.save()
    return create_structure_objects(structure, version)


def _dependency() -> Relation:
    return RelationFactory(name=Relation.DEPENDENCY)


def _pin(holder: Version, target: Version) -> None:
    add_relation(holder, _dependency(), target.dataset, target_version=target)


def _structure_errors(version: Version) -> list[str]:
    return list(
        Comment.objects.filter(object_id=version.pk, type=Comment.STRUCTURE_ERROR).values_list("body", flat=True)
    )


def _elements(doc: dict):
    for type_, elements in doc.items():
        if type_ not in ("spinta", "manifest"):
            for path, element in elements.items():
                yield type_, path, element


# Two datasets that reference each other, and a third that the second one references.
#   B.Office.person -> C.Person,  C.Person.office -> B.Office,  C.Person.region -> A.Region
A_CSV = (
    HEADER
    + f",{GROUP}a,,,,,,,,,,,,,,,,A,\n"
    + PREFIXES
    + ",,,,Region,,,id,,,,,,,,,,\n"
    + ",,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifier,\n"
)
B_CSV_WITHOUT_REFERENCE = (
    HEADER
    + f",{GROUP}b,,,,,,,,,,,,,,,,B,\n"
    + PREFIXES
    + ",,,,Office,,,id,,,,,,,,,,\n"
    + ",,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifier,\n"
)
B_CSV = B_CSV_WITHOUT_REFERENCE + (",,,,,person,ref,/datasets/gov/dep/c/Person,,,,4,,,open,,,Person,\n")
C_CSV = (
    HEADER
    + f",{GROUP}c,,,,,,,,,,,,,,,,C,\n"
    + PREFIXES
    + ",,,,Person,,,id,,,,,,,,,,\n"
    + ",,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifier,\n"
    + ",,,,,office,ref,/datasets/gov/dep/b/Office,,,,4,,,open,,,Office,\n"
    + ",,,,,region,ref,/datasets/gov/dep/a/Region,,,,4,,,open,,,Region,\n"
)


@pytest.mark.django_db
def test_golden_consumer_pinned_to_its_provider_gets_the_provider_region():
    """The golden consumer refers to the provider's Region. Pinned by hand, the walk includes it (the import does not pin)."""
    provider = _version("cross_dataset_provider", "datasets/gov/golden/provider", "Provider", "Provider description")
    consumer = _version("cross_dataset_consumer", "datasets/gov/golden/consumer", "Consumer", "Consumer description")
    _pin(consumer, provider)

    build_manifest(consumer)

    doc = Manifest.objects.get(version=consumer).document
    assert doc["model"]["datasets/gov/golden/provider/Region"]["index"] is None
    assert _structure_errors(consumer) == []


@pytest.fixture
def cycle():
    """A, B and C as drafts. B and C reference each other, C references A. B's first import has no reference yet."""
    a = _import(_dataset(f"{GROUP}a"), A_CSV)
    b_dataset = _dataset(f"{GROUP}b")
    b = _import(b_dataset, B_CSV_WITHOUT_REFERENCE)
    c = _import(_dataset(f"{GROUP}c"), C_CSV)
    b = _import(b_dataset, B_CSV, version=b)
    _pin(c, a)
    _pin(c, b)
    _pin(b, c)
    return a, b, c


@pytest.mark.django_db
def test_cycle_builds_once_and_has_no_error(cycle):
    _, b, _ = cycle

    build_manifest(b)

    assert _structure_errors(b) == []
    assert Manifest.objects.get(version=b).stale is False


@pytest.mark.django_db
def test_cycle_each_version_is_read_once_and_the_root_is_not_included(cycle):
    a, b, c = cycle

    documents = lt_dependencies(b)

    assert [pin.pk for pin in pinned_versions(b)] == [c.pk]
    assert len(documents) == 2
    models = [set(doc["model"]) for doc in documents]
    assert {f"{GROUP}a/Region"} in models
    assert {f"{GROUP}c/Person"} in models
    assert all(f"{GROUP}b/Office" not in doc["model"] for doc in documents)


@pytest.mark.django_db
@pytest.mark.parametrize("order", [0, 1])
def test_cycle_pruned_in_either_order_gives_no_error(cycle, order):
    a, b, c = cycle
    documents = [as_lt(render_manifest(a)), as_lt(render_manifest(c))]
    if order:
        documents.reverse()

    doc = adapter.copy(as_lt(render_manifest(b)), "simple", include=documents)

    assert adapter.check(doc) == []
    assert f"{GROUP}c/Person" in doc["model"]
    # B refers to C.Person only, so A.Region is pruned.
    assert f"{GROUP}a/Region" not in doc["model"]


@pytest.mark.django_db
def test_cycle_include_order_gives_the_same_document(cycle):
    a, b, c = cycle
    own = as_lt(render_manifest(b))

    forward = adapter.copy(own, "simple", include=[as_lt(render_manifest(c)), as_lt(render_manifest(a))])
    backward = adapter.copy(own, "simple", include=[as_lt(render_manifest(a)), as_lt(render_manifest(c))])

    assert forward == backward


@pytest.mark.django_db
def test_dependency_rows_are_not_in_the_own_rows_of_the_resource(cycle):
    """The rows of the resource are the same with and without dependencies. Dependency elements have no index."""
    _, b, _ = cycle
    own = as_lt(render_manifest(b))

    build_manifest(b)
    doc = as_lt(Manifest.objects.get(version=b).document)

    own_rows = {(type_, path): (element["index"], element["given"]) for type_, path, element in _elements(own)}
    kept = {
        (type_, path): (element["index"], element["given"])
        for type_, path, element in _elements(doc)
        if element["index"] is not None
    }
    assert kept == own_rows
    dependencies = {path for _, path, element in _elements(doc) if element["index"] is None}
    assert dependencies
    assert all(not path.startswith(f"{GROUP}b/") for path in dependencies)


@pytest.mark.django_db
def test_pinned_versions_skip_a_row_that_is_not_held_by_a_version(cycle):
    a, b, c = cycle
    DatasetRelationFactory(relation=_dependency(), dataset=b.dataset, part_of=a.dataset, target_version=a)

    assert [pin.pk for pin in pinned_versions(b)] == [c.pk]


@pytest.mark.django_db
def test_pinned_versions_skip_a_pin_with_no_target(cycle):
    a, b, _ = cycle
    row = add_relation(b, _dependency(), a.dataset)
    pin_relation(row, None)  # a cleared pin: no target

    assert all(pin.pk != a.pk for pin in pinned_versions(b))


# An information system that the dataset takes as its base. The system depends on A, so the walk reaches A
# through the base, and the base's Country refers to A.Region.
IS_CSV = (
    HEADER
    + f",{GROUP}is,,,,,,,,,,,,,,,,IS,\n"
    + PREFIXES
    + ",,,,Country,,,id,,,,,,public,,,,\n"
    + ",,,,,id,integer,,,,,5,,,open,dct:identifier,,Identifier,\n"
    + ",,,,,region,ref,/datasets/gov/dep/a/Region,,,,4,,,open,,,Region,\n"
)
# The dataset under the system. Country is public and matches the base, Town is public with no match, Secret is private.
CHILD_CSV = (
    HEADER
    + f",{GROUP}child,,,,,,,,,,,,,,,,Child,\n"
    + PREFIXES
    + ",,,,Country,,,id,,,,,,public,,,,\n"
    + ",,,,,id,integer,,,,,5,,,open,,,Identifier,\n"
    + ",,,,Town,,,id,,,,,,public,,,,\n"
    + ",,,,,id,integer,,,,,5,,,open,,,Identifier,\n"
    + ",,,,Secret,,,id,,,,,,private,,,,\n"
    + ",,,,,id,integer,,,,,5,,,open,,,Identifier,\n"
)


@pytest.fixture
def based():
    """A child of an information system. The system pins A, and the child pins the system as its base."""
    a = _import(_dataset(f"{GROUP}a"), A_CSV)
    information_system = _dataset(f"{GROUP}is", subclass=DCATResourceSubclass.INFORMATION_SYSTEM)
    is_version = _import(information_system, IS_CSV)
    _pin(is_version, a)
    child_dataset = _dataset(f"{GROUP}child", parent=information_system)
    child = _import(child_dataset, CHILD_CSV)
    pin_base(child, is_version)
    return a, is_version, child


@pytest.mark.django_db
def test_dataset_without_base_has_no_base_arguments():
    version = _import(_dataset(f"{GROUP}a"), A_CSV)

    assert base_arguments(version) == {}
    assert version.base_id is None
    build_manifest(version)
    assert Manifest.objects.get(version=version).stale is False


@pytest.mark.django_db
def test_base_arguments_link_the_base_and_its_visibility(based):
    _, is_version, child = based

    arguments = lt_arguments(child)

    assert arguments["base_visibility"] == ["public", "package"]
    assert arguments["base"] == [as_lt(render_manifest(is_version))]


@pytest.mark.django_db
def test_public_model_without_match_gets_default_base_not_found(based):
    _, _, child = based

    errors: list[dict] = []
    doc = adapter.copy(
        as_lt(render_manifest(child)),
        "simple",
        on_error=lambda error, _raised: errors.append(error),
        **lt_arguments(child),
    )

    found = [error for error in errors if error["code"] == "DefaultBaseNotFound"]
    assert [error["context"]["model"] for error in found] == [f"{GROUP}child/Town"]
    assert doc["model"][f"{GROUP}child/Country"]["implied"]["base"] == f"{GROUP}is/Country"


@pytest.mark.django_db
def test_build_manifest_stores_default_base_not_found_as_one_comment(based):
    _, _, child = based

    build_manifest(child)

    errors = _structure_errors(child)
    assert len(errors) == 1
    assert "Town" in errors[0]


@pytest.mark.django_db
def test_matched_model_gets_its_base_element(based):
    _, _, child = based

    doc = adapter.copy(as_lt(render_manifest(child)), "simple", **lt_arguments(child))

    assert doc["model"][f"{GROUP}child/Country"]["implied"]["base"] == f"{GROUP}is/Country"
    assert f"{GROUP}child//{GROUP}is/Country" in doc["base"]


@pytest.mark.django_db
def test_private_model_without_match_gets_no_error(based):
    _, _, child = based

    build_manifest(child)

    assert not any("Secret" in error for error in _structure_errors(child))


@pytest.mark.django_db
def test_base_model_is_kept_and_the_pins_of_the_base_are_walked(based):
    """The base element keeps IS.Country (a dependency, no index). The system pins A, so A is walked. Its Region is
    pruned, because the child refers to no property of A."""
    a, is_version, child = based

    build_manifest(child)

    doc = Manifest.objects.get(version=child).document
    assert doc["model"][f"{GROUP}is/Country"]["index"] is None
    assert f"{GROUP}a/Region" not in doc["model"]
    assert render_manifest(a) in dependency_documents(child)
    # Only Town has no match. The base and its dependencies are clean.
    assert [error for error in _structure_errors(child) if "Town" not in error] == []


def _without_errors(doc: dict) -> dict:
    """The document with the element errors left out. A second copy does not carry the base errors onto the elements."""
    return {
        type_: {
            path: {key: value for key, value in element.items() if key != "errors"}
            for path, element in elements.items()
        }
        if type_ not in ("spinta", "manifest")
        else elements
        for type_, elements in doc.items()
    }


@pytest.mark.django_db
def test_two_calls_and_one_call_give_the_same_document(based):
    """The sample's order (base, then include) and one call with both (S3) give the same document."""
    _, _, child = based
    own = as_lt(render_manifest(child))
    include = lt_dependencies(child)

    two = adapter.copy(adapter.copy(own, "simple", **lt_arguments(child)), "simple", include=include)
    one = adapter.copy(own, "simple", include=include, **lt_arguments(child))

    assert _without_errors(two) == _without_errors(one)
    assert adapter.check(two) == []
    assert f"{GROUP}is/Country" in two["model"]


@pytest.mark.django_db
def test_include_after_base_keeps_the_base_model(based):
    _, _, child = based

    doc = adapter.copy(
        adapter.copy(as_lt(render_manifest(child)), "simple", **lt_arguments(child)),
        "simple",
        include=lt_dependencies(child),
    )

    assert f"{GROUP}is/Country" in doc["model"]
    assert adapter.check(doc) == []


@pytest.mark.django_db
@pytest.mark.xfail(strict=True, reason="check does not report a base that points to a missing model (spec 6.9, open)")
def test_check_reports_a_base_element_that_points_to_a_missing_model(based):
    _, _, child = based
    doc = adapter.copy(as_lt(render_manifest(child)), "simple", **lt_arguments(child))
    del doc["model"][f"{GROUP}is/Country"]

    assert adapter.check(doc) != []
