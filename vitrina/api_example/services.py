import datetime
from typing import Any

import yaml
from django.db.models import Q
from django.utils.translation import gettext as _

from vitrina.api_example.models import ApiExample
from vitrina.datasets.models import Dataset
from vitrina.structure.models import Model, Property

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
    return True


def validate_examples(documents: list, models: dict[str, dict[str, str]]) -> list[str]:
    """Check documents against `{model full name: {property name: type}}` and return error messages."""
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
        props = models[model_name]
        for key, value in doc.items():
            if key in META_KEYS:
                continue
            if key not in props:
                errors.append(
                    _("{number} įrašas ({model}): savybė {prop} nerasta modelyje.").format(
                        number=number, model=model_name, prop=key
                    )
                )
            elif not value_matches_type(value, props[key]):
                errors.append(
                    _("{number} įrašas ({model}): savybės {prop} reikšmė {value} neatitinka tipo {type}.").format(
                        number=number, model=model_name, prop=key, value=repr(value), type=props[key]
                    )
                )
    return errors


def _response_value(value: Any, dtype: str) -> Any:
    """A YAML value as Spinta would return it in JSON."""
    base_type = (dtype.split() or [""])[0]
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        if base_type == "ref":
            return {"_id": value.get("_id")}
        return {str(key): _response_value(item, "") for key, item in value.items()}
    if isinstance(value, list):
        return [_response_value(item, "") for item in value]
    if base_type in STRING_TYPES and isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return value


def to_response_rows(documents: list, model_name: str, props: dict[str, str]) -> list[dict]:
    """Records of one model shaped like Spinta returns them: `_type`, `_id` and the model's properties."""
    rows = []
    for doc in documents:
        if not isinstance(doc, dict) or doc.get("_type") != model_name:
            continue
        row = {"_type": model_name, "_id": doc.get("_id")}
        for name, dtype in props.items():
            if name in doc:
                row[name] = _response_value(doc[name], dtype or "")
        rows.append(row)
    return rows


def get_model_props(model: Model, prop_filter: Q | None = None) -> dict[str, str]:
    """`{property name: type}` of the model, inherited ones included; `prop_filter` keeps only the matching."""
    props = {}
    # Farthest base first, so that nearer declarations override.
    for queryset in [*reversed(model.get_base_props().values()), model.get_given_props()]:
        for prop in queryset:
            if metadata := prop.metadata.first():
                props[metadata.name] = (prop.pk, metadata.type)
    if prop_filter is not None:
        allowed = set(
            Property.objects.filter(pk__in=[pk for pk, _type in props.values()])
            .filter(prop_filter)
            .values_list("pk", flat=True)
        )
        props = {name: value for name, value in props.items() if value[0] in allowed}
    return {name: dtype for name, (_pk, dtype) in props.items()}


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
    documents = read_examples(model.dataset)
    if not documents:
        return None
    rows = to_response_rows(documents, model.full_name, get_model_props(model, prop_filter))
    if uuid:
        return next((row for row in rows if str(row.get("_id")) == uuid), None)
    return {"_data": rows} if rows else None


def with_example_data(
    data: dict,
    model: Model,
    uuid: str | None = None,
    limit: int = 1,
    prop_filter: Q | None = None,
) -> tuple[dict, bool]:
    """Spinta's answer, or example data when Spinta has no data of the model. Second value tells which."""
    if not has_no_data(data):
        return data, False
    example = get_example_data(model, uuid, prop_filter)
    if example is None:
        return data, False
    if not uuid:
        example = {"_data": example["_data"][:limit]}
    return example, True
