"""The diff of an element against its parent variation and the change kind it forces (spec 6.2, 6.7).

Pure functions: no database access. The writers in `services.py` store their result on `VersionElement`.
"""

from collections.abc import Mapping
from typing import Any

from vitrina.structure import ChangeKind

# Not part of the diff (6.2): the identity and the position of an element.
NOT_COMPARED = frozenset({"uuid", "index"})

# The key prefix of an implied value in `change` (6.2).
IMPLIED_PREFIX = "implied."

# Translated text: compared as the map of language to text, so a null or an empty text is no value (6.9).
TRANSLATED_FIELDS = frozenset({"title", "description"})

# A field whose change is MAJOR whenever it changes (6.7). A rename is a change of `name`.
MAJOR_FIELDS = frozenset({"name", "type", "type_args", "ref", "uri"})

# A link to the owning element: a change moves the element to another parent (6.7). `prefix_uuid` is open (6.9).
# `parent_uuid` and `parent_element_type_id` are the parent of a structure comment (task 35-0-1).
PARENT_LINK_FIELDS = frozenset({"model_uuid", "enum_uuid", "param_uuid", "parent_uuid", "parent_element_type_id"})

# Boolean fields: only false (or unset) becoming true is MAJOR (6.7).
TIGHTENED_FIELDS = frozenset({"required", "unique"})


def diff(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    implied_before: Mapping[str, Any] | None = None,
    implied_after: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]] | None:
    """Each given field, and each implied value (as `implied.<field>`), whose value differs, with both values.

    `implied_before` is the parent row's implied values. None means the parent was never written back, so there is no
    implied part to compare. None when nothing differs.
    """
    change = _changed(previous, current, exclude=NOT_COMPARED)
    if implied_before is not None:
        change.update(_changed(implied_before, implied_after or {}, prefix=IMPLIED_PREFIX))
    return change or None


def kind_of(change: Mapping[str, Any] | None) -> ChangeKind | None:
    """The highest kind of the fields in `change`: MAJOR if any field is MAJOR, else PATCH. None for no change."""
    if not change:
        return None
    if any(_field_kind(key, values) == ChangeKind.MAJOR for key, values in change.items()):
        return ChangeKind.MAJOR
    return ChangeKind.PATCH


def _changed(
    before: Mapping[str, Any], after: Mapping[str, Any], prefix: str = "", exclude: frozenset[str] = frozenset()
) -> dict[str, dict[str, Any]]:
    fields = (before.keys() | after.keys()) - exclude
    return {
        prefix + field: {"old": before.get(field), "new": after.get(field)}
        for field in sorted(fields)
        if _comparable(field, before.get(field)) != _comparable(field, after.get(field))
    }


def _comparable(field: str, value: Any) -> Any:
    """The value as it is compared: a translated text keeps only its non-empty languages, and an empty text is None."""
    if field not in TRANSLATED_FIELDS:
        return value
    if isinstance(value, Mapping):
        return {language: text for language, text in value.items() if text not in (None, "")} or None
    return value or None


def _field_kind(key: str, values: Mapping[str, Any]) -> ChangeKind:
    """The kind of a changed field, or of an implied value, which takes the kind of its field (6.7)."""
    field = key.removeprefix(IMPLIED_PREFIX)
    old, new = values["old"], values["new"]
    if field in MAJOR_FIELDS or field in PARENT_LINK_FIELDS:
        return ChangeKind.MAJOR
    if field in TIGHTENED_FIELDS:
        return ChangeKind.MAJOR if bool(new) and not bool(old) else ChangeKind.PATCH
    # Every other field (6.7): title, description, source, prepare, eli, status, level_given, access, visibility,
    # level, average_level, prepare_ast, and any new field.
    return ChangeKind.PATCH
