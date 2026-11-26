"""The only module that calls `spinta.lib` (spec 6.6). Other modules call these wrappers.

The Spinta version is pinned and tested here. Only the public API of `spinta.lib` is used.
"""

from __future__ import annotations

from typing import Any

from spinta.lib import ManifestError, Manifests, RawSource, ReadFormat, SimpleManifest, Spinta, WriteFormat

# One per process. Its calls take its own lock, so they run one after another (exchange 3.4).
_spinta = Spinta()


def version() -> str:
    """The running Spinta version."""
    return _spinta.version


def copy(
    manifest: Manifests | RawSource,
    format: ReadFormat | WriteFormat | None = None,
    **options: Any,
) -> SimpleManifest | str | bytes | None:
    """`Spinta.copy`: read a raw source to `simple`, or write a `simple` document in `format`."""
    return _spinta.copy(manifest, format, **options)


def check(manifest: Manifests, **options: Any) -> list[ManifestError]:
    """`Spinta.check`: the errors of a `simple` document, without a backend."""
    return _spinta.check(manifest, **options)
