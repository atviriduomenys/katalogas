"""The only module that calls `spinta.lib` (spec 6.6). Other modules call these wrappers.

The Spinta version is pinned and tested here. Only the public API of `spinta.lib` is used, and of
`spinta.spyna` the expression functions `parse` and `unparse`.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

import lark
import spinta.spyna as spyna
from django.conf import settings
from spinta.cli.manifest import copy_manifest
from spinta.core.context import create_context
from spinta.lib import ManifestError, Manifests, RawSource, ReadFormat, SimpleManifest, Spinta, WriteFormat

# One per process. Its calls take its own lock, so they run one after another (exchange 3.4).
_spinta = Spinta()

# The keys whose value is a map of language to text in a Manifest document (spec 6.9). Spinta takes one text.
TRANSLATED = ("title", "description")
# The sections of a document that are not element types (exchange 4.1).
SECTIONS = ("spinta", "manifest")


def languages() -> list[str]:
    """The languages of the application, in the order of `settings.LANGUAGES`."""
    return [code for code, _name in settings.LANGUAGES]


def flatten(document: Mapping[str, Any], language: str) -> dict[str, Any]:
    """The document of one language, as Spinta takes it (spec 6.9).

    Each map of a translated key is replaced by its text in `language`. An element with no text in `language` has no key.
    The other values are kept, and the input is not changed.
    """
    flat: dict[str, Any] = {}
    for type_, value in deepcopy(dict(document)).items():
        if type_ in SECTIONS:
            flat[type_] = value
            continue
        flat[type_] = {
            path: {
                **element,
                "given": _flatten_values(element.get("given"), language),
                "implied": _flatten_values(element.get("implied"), language),
            }
            for path, element in value.items()
        }
    return flat


def _flatten_values(values: Mapping[str, Any] | None, language: str) -> dict[str, Any] | None:
    if values is None:
        return None
    flat = {}
    for key, value in values.items():
        if key in TRANSLATED and isinstance(value, Mapping):
            if text := value.get(language):
                flat[key] = text
        else:
            flat[key] = value
    return flat


def unflatten(documents: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The document with language maps, from one flattened document per language (spec 6.9).

    The elements are matched by type and path. A translated key becomes a map of the languages that give it a text. The
    other values are the same in every language, so the first one is kept. The errors of every language are kept once.
    """
    merged: dict[str, Any] = {}
    for language, document in documents.items():
        for type_, elements in document.items():
            if type_ in SECTIONS:
                merged.setdefault(type_, deepcopy(elements))
                continue
            target = merged.setdefault(type_, {})
            for path, element in elements.items():
                entry = target.get(path)
                if entry is None:
                    entry = {key: deepcopy(value) for key, value in element.items() if key not in _ELEMENT_VALUES}
                    entry.update(given={}, implied=None, errors=[])
                    target[path] = entry
                entry["given"] = _merge_values(entry["given"], element.get("given"), language)
                if element.get("implied") is not None:
                    entry["implied"] = _merge_values(entry["implied"], element["implied"], language)
                for error in element.get("errors") or []:
                    if error not in entry["errors"]:
                        entry["errors"].append(deepcopy(error))
    return merged


_ELEMENT_VALUES = ("given", "implied", "errors")


def _merge_values(merged: Mapping[str, Any] | None, values: Mapping[str, Any] | None, language: str) -> dict[str, Any]:
    result = dict(merged or {})
    for key, value in (values or {}).items():
        if key in TRANSLATED:
            result[key] = {**result.get(key, {}), language: value}
        elif key not in result:
            result[key] = deepcopy(value)
    return result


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


class RdfReadError(Exception):
    """The RDF file cannot be read by Spinta."""


def rdf_to_csv(content: bytes) -> bytes:
    """The DSA rows of a Turtle document, as CSV bytes (spec 6.6, D-095).

    `Spinta.copy` does not read RDF, so the CLI function behind `spinta copy` writes the CSV into a temporary folder, which
    is removed after the call. Remote imports stay off (`rdf_fetch_remote`). A read error raises.
    """
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder, "input.ttl")
        target = Path(folder, "manifest.csv")
        source.write_bytes(content)
        try:
            copy_manifest(create_context("cli"), manifests=[str(source)], output=str(target), source=False)
        except SystemExit as exc:
            raise RdfReadError("The RDF file cannot be read.") from exc
        return target.read_bytes()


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
