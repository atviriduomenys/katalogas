"""The only module that calls `spinta.lib` (spec 6.6). Other modules call these wrappers.

The Spinta version is pinned and tested here. Only the public API of `spinta.lib` is used, and of
`spinta.spyna` the expression functions `parse` and `unparse`.
"""

from __future__ import annotations

from typing import Any

import lark
import spinta.spyna as spyna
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


def export(manifest: Manifests, format: WriteFormat) -> bytes | str | None:
    """`Spinta.copy` for an export. Its errors are not reported: the Manifest job checks them on import (6.5).

    `None` when Spinta cannot write a table, because one of its elements has no table form.
    """
    return _spinta.copy(manifest, format, on_error=_ignore_error)


def _ignore_error(error: ManifestError, raised: bool) -> None:
    """`on_error` that drops the errors of an export."""


def check(manifest: Manifests, **options: Any) -> list[ManifestError]:
    """`Spinta.check`: the errors of a `simple` document, without a backend."""
    return _spinta.check(manifest, **options)


def parse_expression(value: Any) -> Any:
    """`spinta.spyna.parse`: the AST of an expression. A value that is not a string is returned as it is."""
    return spyna.parse(value)


def canonical_expression(value: str | None) -> str:
    """The text Spinta writes for an expression (`spinta.spyna.unparse`): literals in single quotes.

    A value that does not parse is kept as it is.
    """
    if not value:
        return value or ""
    try:
        ast = spyna.parse(value)
    except lark.exceptions.LarkError:
        return value
    return spyna.unparse(ast)
