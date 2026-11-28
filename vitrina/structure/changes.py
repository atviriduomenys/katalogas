"""The diff of an element against its parent variation and the change kind it forces (spec 6.2, 6.7).

Pure functions: no database access. The writers in `services.py` store their result on `VersionElement`.
"""

from collections.abc import Mapping
from typing import Any

from vitrina.structure import ChangeKind

# Not part of the diff (6.2): identity, order, and values derived when the Manifest is built.
NOT_COMPARED = frozenset({"uuid", "index", "level", "average_level", "prepare_ast"})

# A field whose change is MAJOR whenever it changes (6.7). A rename is a change of `name`.
MAJOR_FIELDS = frozenset({"name", "type", "type_args", "ref", "uri"})

# A link to the owning element: a change moves the element to another parent (6.7). `prefix_uuid` is open (6.9).
PARENT_LINK_FIELDS = frozenset({"model_uuid", "enum_uuid", "param_uuid"})

# Boolean fields: only false (or unset) becoming true is MAJOR (6.7).
TIGHTENED_FIELDS = frozenset({"required", "unique"})


def diff(previous: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, dict[str, Any]] | None:
    """Each field whose stored value differs, with both values. None when nothing differs."""
    fields = (previous.keys() | current.keys()) - NOT_COMPARED
    change = {
        field: {"old": previous.get(field), "new": current.get(field)}
        for field in sorted(fields)
        if previous.get(field) != current.get(field)
    }
    return change or None


def kind_of(change: Mapping[str, Any] | None) -> ChangeKind | None:
    """The highest kind of the fields in `change`: MAJOR if any field is MAJOR, else PATCH. None for no change."""
    if not change:
        return None
    if any(_field_kind(field, values) == ChangeKind.MAJOR for field, values in change.items()):
        return ChangeKind.MAJOR
    return ChangeKind.PATCH


def _field_kind(field: str, values: Mapping[str, Any]) -> ChangeKind:
    old, new = values["old"], values["new"]
    if field in MAJOR_FIELDS or field in PARENT_LINK_FIELDS:
        return ChangeKind.MAJOR
    if field in TIGHTENED_FIELDS:
        return ChangeKind.MAJOR if bool(new) and not bool(old) else ChangeKind.PATCH
    # Every other field (6.7): title, description, source, prepare, eli, status, level_given, access, visibility,
    # and any new field.
    return ChangeKind.PATCH
