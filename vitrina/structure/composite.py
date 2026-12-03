"""The composite of a UAPI service version: the Manifest of each member dataset version, merged (spec 6.5, 6.10).

The members are merged in the tree order of their datasets (decided in task 46). A released service version caches its
composite in its own `Manifest` row, since its members do not change after the release (spec 6.5). A draft builds it each time.
"""

from __future__ import annotations

from typing import Any

from django.utils import timezone

from vitrina.structure import spinta as spinta_adapter
from vitrina.structure.manifest_build import build_manifest, ready_manifest
from vitrina.structure.models import Manifest, ManifestState, ServiceMember, Version


def member_order(service_version: Version) -> list[ServiceMember]:
    """The members of `service_version` in the tree order of their datasets (spec 6.10, the dataset order of a service)."""
    return list(
        ServiceMember.objects.filter(service_version=service_version)
        .select_related("object", "version")
        .order_by("object__path")
    )


def build_composite(service_version: Version) -> dict[str, Any]:
    """The composite of `service_version`, built now from the Manifest of each member, in `member_order`.

    Spinta merges the documents in list order: an element that two of them hold keeps the index of the first one.
    """
    documents = [
        (ready_manifest(member.version) or build_manifest(member.version)).document
        for member in member_order(service_version)
    ]
    if not documents:
        return {}
    return spinta_adapter.unflatten(
        {
            language: spinta_adapter.copy(
                [spinta_adapter.flatten(document, language) for document in documents], "simple"
            )
            for language in spinta_adapter.languages()
        }
    )


def cache_composite(service_version: Version) -> dict[str, Any]:
    """Builds the composite of the released `service_version` and keeps it in its `Manifest` row (spec 6.5)."""
    document = build_composite(service_version)
    Manifest.objects.update_or_create(
        version=service_version,
        defaults={
            "document": document,
            "spinta_version": spinta_adapter.version(),
            "stale": False,
            "state": ManifestState.DONE,
            "built_at": timezone.now(),
            "task_id": None,
            "error": None,
        },
    )
    return document


def composite_of(service_version: Version) -> dict[str, Any]:
    """The composite of `service_version`: the cached one when it is released and current, else built now (spec 6.5)."""
    if service_version.draft:
        return build_composite(service_version)
    manifest = Manifest.objects.filter(version=service_version).first()
    if manifest is not None and not manifest.stale and manifest.document is not None:
        return manifest.document
    return cache_composite(service_version)
