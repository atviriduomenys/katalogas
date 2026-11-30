"""Test helpers for structure imports."""

from vitrina.structure import spinta as adapter
from vitrina.structure.manifest import render_manifest
from vitrina.structure.manifest_build import base_arguments, build_manifest, dependency_documents
from vitrina.structure.services import create_structure_objects
from vitrina.structure.spinta import flatten, unflatten


def import_structure(structure, metadata_version=None):
    """Import a structure and build its Manifest, as the post-processing job does, so exports can read it (spec 6.5)."""
    version = create_structure_objects(structure, metadata_version)
    if version is not None:
        build_manifest(version)
    return version


def as_lt(document: dict) -> dict:
    """The document in Lithuanian, as Spinta takes it: each language map is its Lithuanian text (spec 6.9)."""
    return flatten(document, "lt")


def lt_arguments(version) -> dict:
    """The `copy` arguments of `version`'s base, in Lithuanian (spec 6.9). Empty when there is no base."""
    return {
        key: [as_lt(document) for document in value] if key == "base" else value
        for key, value in base_arguments(version).items()
    }


def lt_dependencies(version) -> list[dict]:
    """The dependency documents of `version`, in Lithuanian (spec 6.4, 6.5)."""
    return [as_lt(document) for document in dependency_documents(version)]


def expected_manifest(version) -> dict:
    """The document a Manifest of `version` holds: the Spinta copy of each language, merged back into the maps (spec 6.9)."""
    own = render_manifest(version)
    return unflatten({language: adapter.copy(flatten(own, language), "simple") for language in adapter.languages()})
