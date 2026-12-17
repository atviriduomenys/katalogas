import base64
import datetime
import uuid
from typing import Any

import yaml
from django.db.models import Q
from django.utils.translation import gettext as _

from vitrina.api_example.models import ApiExample
from vitrina.datasets.models import Dataset
from vitrina.structure.models import Model, Property
from vitrina.structure.services import get_data_from_spinta

META_KEYS = {"_type", "_id", "_revision"}

# DSA types without a simple check are accepted as they are.
STRING_TYPES = {"string", "text", "url", "uri"}

# Spinta error codes meaning it has no such model or record.
NOT_FOUND_CODES = {"ItemDoesNotExist", "ModelNotFound", "NodeNotFound"}


def parse_examples(content: str) -> list:
    """Return YAML documents, skipping empty ones. Raises yaml.YAMLError."""
    return [doc for doc in yaml.safe_load_all(content) if doc is not None]


def _is_iso(value: str, parser) -> bool:
    try:
        parser(value)
    except ValueError:
        return False
    return True


def value_matches_type(value: Any, dtype: str) -> bool:
    if value is None:
        return True
    parts = (dtype or "").split()
    dtype = parts[0] if parts else ""
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if dtype == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if dtype == "number":
        return is_number
    if dtype == "boolean":
        return isinstance(value, bool)
    if dtype in STRING_TYPES:
        return isinstance(value, str) or is_number
    if dtype == "date":
        if isinstance(value, datetime.datetime):
            return False
        return isinstance(value, datetime.date) or (
            isinstance(value, str) and _is_iso(value, datetime.date.fromisoformat)
        )
    if dtype == "datetime":
        return isinstance(value, datetime.datetime) or (
            isinstance(value, str) and _is_iso(value, datetime.datetime.fromisoformat)
        )
    if dtype == "ref":
        return isinstance(value, dict) and "_id" in value
    if dtype == "object":
        return isinstance(value, dict)
    if dtype == "array":
        return isinstance(value, (list, tuple, set))
    return True


def is_uuid(value: Any) -> bool:
    """Whether the value is a record id that Spinta and the getone page accept."""
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _has_fields(props: dict[str, str], path: str) -> bool:
    """Whether the structure declares properties of an object at `path`, such as `path.name`."""
    return any(name.startswith(f"{path}.") for name in props)


def _has_items(props: dict[str, str], path: str) -> bool:
    """Whether the structure declares items of an array at `path`, such as `path[]` or `path[].name`."""
    return any(name.startswith(f"{path}[]") for name in props)


def _check_value(path: str, value: Any, props: dict[str, str]) -> list[tuple[str, Any, str | None]]:
    """Problems of a value at a property path: `(path, value, type)`, with type None for an unknown property."""
    dtype = props.get(path)
    has_fields, has_items = _has_fields(props, path), _has_items(props, path)
    if dtype is None and not (has_fields or has_items):
        return [(path, value, None)]
    if value is None:
        return []
    if dtype and dtype.split()[0] == "ref":
        return [] if value_matches_type(value, dtype) else [(path, value, dtype)]
    if isinstance(value, dict) and has_fields:
        return [problem for key, item in value.items() for problem in _check_value(f"{path}.{key}", item, props)]
    if isinstance(value, (list, tuple, set)) and has_items:
        return [problem for item in value for problem in _check_value(f"{path}[]", item, props)]
    if has_items and not isinstance(value, (list, tuple, set)):
        return [(path, value, "array")]
    if dtype is None:
        # A container the structure declares only through its nested properties.
        return [(path, value, "object" if has_fields else "array")]
    return [] if value_matches_type(value, dtype) else [(path, value, dtype)]


def validate_examples(documents: list, models: dict[str, dict[str, str]]) -> list[str]:
    """Check documents against `{model full name: {property path: type}}` and return error messages."""
    errors = []
    for number, doc in enumerate(documents, start=1):
        if not isinstance(doc, dict):
            errors.append(_("{number} įrašas nėra objektas.").format(number=number))
            continue
        model_name = doc.get("_type")
        if not model_name:
            errors.append(_("{number} įraše nenurodytas _type.").format(number=number))
            continue
        if not isinstance(model_name, str) or model_name not in models:
            errors.append(
                _("{number} įrašas: modelis {model} nerastas duomenų rinkinio struktūroje.").format(
                    number=number, model=model_name
                )
            )
            continue
        if "_id" in doc and not is_uuid(doc["_id"]):
            errors.append(
                _("{number} įrašas ({model}): _id reikšmė {value} nėra UUID.").format(
                    number=number, model=model_name, value=repr(doc["_id"])
                )
            )
        props = models[model_name]
        for key, value in doc.items():
            if key in META_KEYS:
                continue
            for path, bad_value, dtype in _check_value(str(key), value, props):
                if dtype is None:
                    errors.append(
                        _("{number} įrašas ({model}): savybė {prop} nerasta modelyje.").format(
                            number=number, model=model_name, prop=path
                        )
                    )
                else:
                    errors.append(
                        _("{number} įrašas ({model}): savybės {prop} reikšmė {value} neatitinka tipo {type}.").format(
                            number=number, model=model_name, prop=path, value=repr(bad_value), type=dtype
                        )
                    )
    return errors


def _is_visible(path: str, props: dict[str, str], visible: dict[str, str]) -> bool:
    if path in props:
        return path in visible
    return _has_fields(visible, path) or _has_items(visible, path)


def _response_value(value: Any, path: str, props: dict[str, str], visible: dict[str, str]) -> Any:
    """A YAML value as Spinta would return it in JSON, without nested properties the user may not see."""
    if value is None:
        return None
    base_type = (props.get(path) or "").split()[0:1]
    has_fields, has_items = _has_fields(props, path), _has_items(props, path)
    if base_type == ["ref"]:
        return {"_id": _response_id(value.get("_id"))} if isinstance(value, dict) else None
    # Shapes are checked before the contents, as older uploads were not checked against them.
    if has_items and not _is_visible(f"{path}[]", props, visible):
        return []
    if has_fields and not isinstance(value, dict):
        return None
    if has_items and not isinstance(value, (list, tuple, set)):
        return None
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {
            str(key): _response_value(item, f"{path}.{key}", props, visible)
            for key, item in value.items()
            if not has_fields or _is_visible(f"{path}.{key}", props, visible)
        }
    if isinstance(value, (list, tuple, set)):
        return [_response_value(item, f"{path}[]", props, visible) for item in value]
    if isinstance(value, bytes):
        # Spinta returns binary values base64 encoded.
        return base64.b64encode(value).decode("ascii")
    if base_type and base_type[0] in STRING_TYPES and isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _response_id(value: Any) -> str | None:
    # YAML can read an id as a number or a date; Spinta ids are strings.
    if value is None:
        return None
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    return str(value)


def to_response_rows(
    documents: list,
    model_name: str,
    props: dict[str, str],
    visible: dict[str, str] | None = None,
) -> list[dict]:
    """Records of one model shaped like Spinta returns them: `_type`, `_id` and the properties in `visible`."""
    visible = props if visible is None else visible
    rows = []
    for doc in documents:
        if not isinstance(doc, dict) or doc.get("_type") != model_name:
            continue
        row = {"_type": model_name, "_id": _response_id(doc.get("_id"))}
        for key, value in doc.items():
            if key not in META_KEYS and _is_visible(str(key), props, visible):
                row[str(key)] = _response_value(value, str(key), props, visible)
        rows.append(row)
    return rows


def _load_model_props(model: Model) -> dict[str, tuple[int, str]]:
    """`{property path: (property id, type)}` of the model, inherited ones included."""
    props = {}
    # Farthest base first, so that nearer declarations override.
    for queryset in [*reversed(model.get_base_props().values()), model.get_given_props()]:
        for prop in queryset.prefetch_related("metadata"):
            if metadata := min(prop.metadata.all(), key=lambda item: item.pk, default=None):
                props[metadata.name] = (prop.pk, metadata.type or "")
    return props


def get_model_props(model: Model) -> dict[str, str]:
    """`{property path: type}` of the model, inherited ones included."""
    return {name: dtype for name, (_pk, dtype) in _load_model_props(model).items()}


def _get_visible_props(model: Model, prop_filter: Q | None) -> tuple[dict[str, str], dict[str, str]]:
    """All properties of the model and the ones matching `prop_filter`."""
    loaded = _load_model_props(model)
    props = {name: dtype for name, (_pk, dtype) in loaded.items()}
    if prop_filter is None:
        return props, props
    allowed = set(
        Property.objects.filter(pk__in=[pk for pk, _dtype in loaded.values()])
        .filter(prop_filter)
        .values_list("pk", flat=True)
    )
    return props, {name: dtype for name, (pk, dtype) in loaded.items() if pk in allowed}


def get_dataset_models(dataset: Dataset) -> list[Model]:
    """Models of the latest structure version, which examples are checked against."""
    version = dataset.latest_version()
    return list(Model.objects.filter(dataset=dataset, metadata_version=version).order_by("metadata__name"))


def read_examples(dataset: Dataset) -> list:
    example = ApiExample.objects.filter(dataset=dataset).first()
    if not example or not example.yaml_file:
        return []
    with example.yaml_file.open("rb") as file:
        content = file.read().decode("utf-8")
    try:
        return parse_examples(content)
    except yaml.YAMLError:
        return []


def has_no_data(data: dict) -> bool:
    """Whether Spinta's answer says it has no data: empty, or only not-found errors."""
    if errors := data.get("errors"):
        return all(isinstance(error, dict) and error.get("code") in NOT_FOUND_CODES for error in errors)
    if "_data" in data:
        return not data["_data"]
    return not data


def get_example_data(model: Model, uuid: str | None = None, prop_filter: Q | None = None) -> dict | None:
    """Example data of a model, as Spinta would answer getall (or getone with `uuid`); None if there is none."""
    # Examples are checked against the latest structure version, so only its permissions apply to them.
    latest = model.dataset.latest_version()
    if latest is None or model.metadata_version_id != latest.pk:
        return None
    documents = read_examples(model.dataset)
    if not documents:
        return None
    rows = to_response_rows(documents, model.full_name, *_get_visible_props(model, prop_filter))
    if uuid:
        return next((row for row in rows if str(row.get("_id")) == uuid), None)
    return {"_data": rows} if rows else None


def with_example_data(
    data: dict,
    model: Model,
    uuid: str | None = None,
    limit: int = 1,
    prop_filter: Q | None = None,
    filtered: bool = False,
) -> tuple[dict, bool]:
    """Spinta's answer, or example data when Spinta has no data of the model. Second value tells which."""
    if not has_no_data(data):
        return data, False
    example = get_example_data(model, uuid, prop_filter)
    if example is None:
        return data, False
    # A missing record or an empty filtered result does not mean the model has no data.
    if (uuid or filtered) and not has_no_data(get_data_from_spinta(model, query="limit(1)")):
        return data, False
    if not uuid:
        example = {"_data": example["_data"][:limit]}
    return example, True
