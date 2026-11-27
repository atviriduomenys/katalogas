"""Test helpers for structure imports."""

from vitrina.structure.manifest_build import build_manifest
from vitrina.structure.services import create_structure_objects


def import_structure(structure, metadata_version=None):
    """Import a structure and build its Manifest, as the post-processing job does, so exports can read it (spec 6.5)."""
    version = create_structure_objects(structure, metadata_version)
    if version is not None:
        build_manifest(version)
    return version
