"""The composite of a UAPI service version: the Manifest of each member dataset version, merged (spec 6.5, 6.10).

The members are merged in the tree order of their datasets (decided in task 46). A released service version caches its
composite in its own `Manifest` row, since its members do not change after the release (spec 6.5). A draft builds it each time.
"""

from __future__ import annotations

from typing import Any

from django.utils import timezone

from vitrina.structure import spinta as spinta_adapter
from vitrina.structure.manifest_build import build_manifest, named_as_dependency, ready_manifest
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

    A member's document is named as a dependency document is (D-111), so a released member's header has no major. An element
    that one member holds as its own is kept, and the dependency copies of it in the other members are dropped (D-115).
    Spinta merges the documents in list order: an element that two of them hold keeps the index of the first one.
    """
    members = member_order(service_version)
    documents = [(ready_manifest(member.version) or build_manifest(member.version)).document for member in members]
    if not documents:
        return {}
    flats = {
        language: [
            named_as_dependency(member.version, document, spinta_adapter.flatten(document, language))
            for member, document in zip(members, documents)
        ]
        for language in spinta_adapter.languages()
    }
    for language_flats in flats.values():
        _drop_copies_of_own_elements(language_flats)
    return spinta_adapter.unflatten(
        {language: spinta_adapter.copy(language_flats, "simple") for language, language_flats in flats.items()}
    )


def _drop_copies_of_own_elements(flats: list[dict[str, Any]]) -> None:
    """Drops from each flattened member document the rows without an index whose element another member holds as its own.

    `flats` is changed in place. A row is an own element when it has an index (spec 6.5).
    """
    own = [
        {
            (type_, path)
            for type_, rows in flat.items()
            if type_ not in spinta_adapter.SECTIONS
            for path, row in rows.items()
            if row.get("index") is not None
        }
        for flat in flats
    ]
    for position, flat in enumerate(flats):
        held = set().union(*(own[other] for other in range(len(flats)) if other != position))
        for type_, rows in flat.items():
            if type_ in spinta_adapter.SECTIONS:
                continue
            for path in [path for path, row in rows.items() if row.get("index") is None and (type_, path) in held]:
                del rows[path]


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
