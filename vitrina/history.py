import json
import re
from collections.abc import Callable
from difflib import SequenceMatcher
from collections import defaultdict
from dataclasses import dataclass

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Field, Model, OuterRef, Subquery
from django_tagulous.models import SingleTagField, TagField
from parler.models import TranslatedFieldsModel
from reversion.models import Version


@dataclass(frozen=True)
class FieldChange:
    label: str
    old: str
    new: str
    segments: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class VersionDiff:
    created: bool
    changes: list[FieldChange]


WORD_DIFF_MIN_LENGTH = 200
WORD_DIFF_MAX_LENGTH = 5000


def split_words(text: str) -> list[str]:
    return re.findall(r"\s+|\S+\s*", text)


def word_diff(old: str, new: str) -> tuple[tuple[str, str], ...]:
    old_words = split_words(old)
    new_words = split_words(new)
    segments = []
    matcher = SequenceMatcher(None, old_words, new_words, autojunk=False)
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            segments.append(("equal", "".join(old_words[old_start:old_end])))
        if tag in ("delete", "replace"):
            segments.append(("delete", "".join(old_words[old_start:old_end])))
        if tag in ("insert", "replace"):
            segments.append(("insert", "".join(new_words[new_start:new_end])))
    return tuple(segments)


def make_change(label: str, old: str, new: str) -> FieldChange:
    if WORD_DIFF_MIN_LENGTH < max(len(old), len(new)) <= WORD_DIFF_MAX_LENGTH:
        return FieldChange(label, old, new, word_diff(old, new))
    return FieldChange(label, old, new)


def version_fields(version: Version) -> dict | None:
    try:
        return json.loads(version.serialized_data)[0]["fields"]
    except (ValueError, IndexError, KeyError, TypeError):
        return None


def history_fields(model: type[Model]) -> list[str]:
    if issubclass(model, TranslatedFieldsModel):
        return model.get_translated_fields()
    return getattr(model, "HISTORY_FIELDS", [])


def version_model(version: Version) -> type[Model] | None:
    return ContentType.objects.get_for_id(version.content_type_id).model_class()


def get_previous_versions(versions: list[Version]) -> dict[int, Version]:
    previous_pk = (
        Version.objects.filter(
            db=OuterRef("db"),
            content_type=OuterRef("content_type"),
            object_id=OuterRef("object_id"),
            pk__lt=OuterRef("pk"),
        )
        .order_by("-pk")
        .values("pk")[:1]
    )
    previous_pks = dict(
        Version.objects.filter(pk__in=[version.pk for version in versions])
        .annotate(previous_pk=Subquery(previous_pk))
        .values_list("pk", "previous_pk")
    )
    previous = Version.objects.in_bulk([pk for pk in previous_pks.values() if pk])
    return {pk: previous[previous_pk] for pk, previous_pk in previous_pks.items() if previous_pk}


def changed_fields(model: type[Model], old: dict, new: dict) -> list[tuple[Field, object, object]]:
    changes = []
    for name in history_fields(model):
        if name not in old or name not in new:
            continue
        field = model._meta.get_field(name)
        old_value, new_value = old[name], new[name]
        if isinstance(old_value, list) and isinstance(new_value, list):
            old_value, new_value = sorted(old_value), sorted(new_value)
        if old_value != new_value:
            changes.append((field, old_value, new_value))
    return changes


def is_tag_field(field: Field) -> bool:
    return isinstance(field, (TagField, SingleTagField))


def related_ids(field: Field, value: object) -> list:
    if not field.is_relation or is_tag_field(field) or value is None:
        return []
    return value if isinstance(value, list) else [value]


def object_label(obj: Model) -> str:
    try:
        return str(obj)
    except (AttributeError, ObjectDoesNotExist, TypeError):
        return str(obj.pk)


def load_objects(model: type[Model], ids: set) -> dict:
    return model._default_manager.prefetch_related(*getattr(model, "HISTORY_PREFETCH", [])).in_bulk(list(ids))


def get_labels(ids_by_model: dict[type[Model], set]) -> dict[type[Model], dict[str, str]]:
    return {
        model: {str(pk): object_label(obj) for pk, obj in load_objects(model, ids).items()}
        for model, ids in ids_by_model.items()
    }


def display_value(field: Field, value: object, labels: dict[type[Model], dict[str, str]]) -> str:
    if value is None or value == []:
        return ""
    if is_tag_field(field):
        return ", ".join(sorted(value)) if isinstance(value, list) else str(value)
    if field.is_relation:
        model_labels = labels.get(field.remote_field.model, {})
        return ", ".join(model_labels.get(str(pk), str(pk)) for pk in related_ids(field, value))
    if field.flatchoices:
        return str(dict(field.flatchoices).get(value, value))
    return str(value)


def field_label(model: type[Model], field: Field, fields: dict) -> str:
    label = str(field.verbose_name)
    if issubclass(model, TranslatedFieldsModel):
        return f"{label} ({fields.get('language_code')})"
    return label


def empty_fields(model: type[Model], new: dict) -> dict:
    return {name: "" if isinstance(new.get(name), str) else None for name in history_fields(model)}


def show_all(model: type[Model], fields: dict) -> bool:
    return True


def build_diffs(
    versions: list[Version], can_show: Callable[[type[Model], dict], bool] = show_all
) -> dict[int, VersionDiff]:
    versions = [version for version in versions if (model := version_model(version)) and history_fields(model)]
    previous_versions = get_previous_versions(versions) if versions else {}

    pending = []
    ids_by_model = defaultdict(set)
    diffs = {}
    for version in versions:
        new = version_fields(version)
        if new is None:
            continue
        model = version_model(version)
        previous = previous_versions.get(version.pk)
        created = previous is None
        if created and not issubclass(model, TranslatedFieldsModel):
            diffs[version.pk] = VersionDiff(created=True, changes=[])
            continue
        old = empty_fields(model, new) if created else version_fields(previous)
        if old is None or not (can_show(model, old) and can_show(model, new)):
            continue
        changes = changed_fields(model, old, new)
        for field, old_value, new_value in changes:
            if field.is_relation:
                ids_by_model[field.remote_field.model].update(
                    related_ids(field, old_value) + related_ids(field, new_value)
                )
        pending.append((version, model, new, changes, created))

    labels = get_labels(ids_by_model)
    for version, model, new, changes, created in pending:
        diffs[version.pk] = VersionDiff(
            created=created,
            changes=[
                make_change(
                    field_label(model, field, new),
                    display_value(field, old_value, labels),
                    display_value(field, new_value, labels),
                )
                for field, old_value, new_value in changes
            ],
        )
    return diffs


def parent_key(version: Version, model: type[Model]) -> tuple[type[Model], str] | None:
    if issubclass(model, TranslatedFieldsModel):
        fields = version_fields(version)
        if fields and fields.get("master") is not None:
            return model._meta.get_field("master").related_model, str(fields["master"])
        return None
    generic_keys = [field for field in model._meta.private_fields if isinstance(field, GenericForeignKey)]
    if generic_keys:
        fields = version_fields(version) or {}
        content_type_id = fields.get(generic_keys[0].ct_field)
        object_id = fields.get(generic_keys[0].fk_field)
        if content_type_id is not None and object_id is not None:
            parent_model = ContentType.objects.get_for_id(content_type_id).model_class()
            return parent_model, str(object_id)
    return None


def group_versions(versions: list[Version]) -> dict[tuple[type[Model], str], list[Version]]:
    groups = defaultdict(list)
    for version in versions:
        model = version_model(version)
        key = parent_key(version, model) or (model, str(version.object_id))
        groups[key].append(version)
    return dict(groups)


def merge_diffs(own: VersionDiff | None, children: list[VersionDiff]) -> VersionDiff | None:
    if own is None and not children:
        return None
    changes = (own.changes if own else []) + [change for child in children for change in child.changes]
    return VersionDiff(created=bool(own and own.created), changes=changes)
