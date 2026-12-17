import datetime

import pytest
import yaml

from vitrina.api_example.services import (
    has_no_data,
    parse_examples,
    to_response_rows,
    validate_examples,
    value_matches_type,
)

CITY = "datasets/gov/example/City"
MODELS = {CITY: {"name": "string", "population": "integer", "founded": "date", "country": "ref"}}


def test_parse_examples_skips_empty_documents():
    assert parse_examples("---\n_type: a\n---\n") == [{"_type": "a"}]


def test_parse_examples_raises_on_invalid_yaml():
    with pytest.raises(yaml.YAMLError):
        parse_examples("name: [Vilnius")


@pytest.mark.parametrize(
    "value, dtype, expected",
    [
        (1, "integer", True),
        (True, "integer", False),
        ("1", "integer", False),
        (1.5, "number", True),
        ("daug", "number", False),
        (False, "boolean", True),
        ("taip", "boolean", False),
        ("Vilnius", "string", True),
        (123, "string", True),
        ([1], "string", False),
        (datetime.date(2020, 1, 1), "date", True),
        ("2020-01-01", "date", True),
        ("2020-13-01", "date", False),
        (datetime.datetime(2020, 1, 1, 10, 0), "date", False),
        ("2020-01-01T10:00:00", "datetime", True),
        ("vakar", "datetime", False),
        ({"_id": "x"}, "ref", True),
        ("x", "ref", False),
        ({"a": 1}, "object", True),
        ([1], "object", False),
        ([1], "array", True),
        ({"a": 1}, "array", False),
        (None, "integer", True),
        ("bet kas", "geometry", True),
    ],
)
def test_value_matches_type(value, dtype, expected):
    assert value_matches_type(value, dtype) is expected


def test_validate_examples_accepts_valid_documents():
    documents = [
        {
            "_type": CITY,
            "_id": "0af24a60-00a2-4eab-aeff-bba86204bc98",
            "name": "Vilnius",
            "population": 588000,
            "country": {"_id": "2"},
        }
    ]
    assert validate_examples(documents, MODELS) == []


def test_validate_examples_reports_errors():
    documents = [
        {"_type": CITY, "name": "Vilnius", "pavadinimas": "Vilnius", "population": "daug"},
        {"_type": "datasets/gov/example/Kitas"},
        {"name": "be tipo"},
        "ne objektas",
        {"_type": [CITY]},
    ]
    assert validate_examples(documents, MODELS) == [
        f"1 įrašas ({CITY}): savybė pavadinimas nerasta modelyje.",
        f"1 įrašas ({CITY}): savybės population reikšmė 'daug' neatitinka tipo integer.",
        "2 įrašas: modelis datasets/gov/example/Kitas nerastas duomenų rinkinio struktūroje.",
        "3 įraše nenurodytas _type.",
        "4 įrašas nėra objektas.",
        f"5 įrašas: modelis ['{CITY}'] nerastas duomenų rinkinio struktūroje.",
    ]


def test_to_response_rows_returns_records_of_model_shaped_as_spinta():
    documents = [
        {
            "_type": CITY,
            "_id": "1",
            "name": "Vilnius",
            "founded": datetime.date(1323, 1, 25),
            "country": {"_id": "2", "name": "Lietuva"},
        },
        {"_type": "datasets/gov/example/Country", "_id": "2", "name": "Lietuva"},
    ]
    assert to_response_rows(documents, CITY, MODELS[CITY]) == [
        {"_type": CITY, "_id": "1", "name": "Vilnius", "founded": "1323-01-25", "country": {"_id": "2"}},
    ]


def test_to_response_rows_converts_values_as_spinta():
    documents = [
        {
            "_type": CITY,
            "_id": "1",
            "name": 123,
            "details": {"founded": datetime.date(1323, 1, 25), "rivers": [{"since": datetime.date(1323, 1, 1)}]},
        },
    ]
    props = {"name": "string", "details": "object"}
    assert to_response_rows(documents, CITY, props) == [
        {
            "_type": CITY,
            "_id": "1",
            "name": "123",
            "details": {"founded": "1323-01-25", "rivers": [{"since": "1323-01-01"}]},
        },
    ]


@pytest.mark.parametrize(
    "data, expected",
    [
        ({}, True),
        ({"_data": []}, True),
        ({"errors": [{"code": "ItemDoesNotExist"}]}, True),
        ({"errors": [{"code": "ModelNotFound"}]}, True),
        ({"errors": ["Nepavyko gauti duomenų iš Saugyklos"]}, False),
        ({"errors": [{"code": "InvalidValue"}]}, False),
        ({"_data": [{"_id": "1"}]}, False),
        ({"name": "Vilnius"}, False),
    ],
)
def test_has_no_data(data, expected):
    assert has_no_data(data) is expected


NESTED = {
    CITY: {
        "address.city": "string",
        "tags[]": "string",
        "details": "object",
        "details.public": "string",
        "details.secret": "string",
    }
}


def test_validate_examples_checks_nested_properties_by_path():
    documents = [
        {
            "_type": CITY,
            "address": {"city": "Vilnius"},
            "tags": ["sostinė", 1],
            "details": {"public": "a", "secret": "b"},
        },
        {"_type": CITY, "address": {"town": "Vilnius"}, "tags": [["sostinė"]]},
        {"_type": CITY, "address": "Vilnius"},
    ]
    assert validate_examples(documents, NESTED) == [
        f"2 įrašas ({CITY}): savybė address.town nerasta modelyje.",
        f"2 įrašas ({CITY}): savybės tags[] reikšmė ['sostinė'] neatitinka tipo string.",
        f"3 įrašas ({CITY}): savybės address reikšmė 'Vilnius' neatitinka tipo object.",
    ]


def test_to_response_rows_hides_nested_properties_user_cannot_see():
    documents = [
        {
            "_type": CITY,
            "_id": datetime.date(2020, 1, 1),
            "address": {"city": "Vilnius"},
            "details": {"public": "a", "secret": "b"},
        },
    ]
    props = NESTED[CITY]
    visible = {name: dtype for name, dtype in props.items() if name != "details.secret"}
    assert to_response_rows(documents, CITY, props, visible) == [
        {"_type": CITY, "_id": "2020-01-01", "address": {"city": "Vilnius"}, "details": {"public": "a"}},
    ]


def test_to_response_rows_hides_array_items_user_cannot_see():
    documents = [{"_type": CITY, "_id": "1", "tags": ["sostinė"], "codes": [{"code": "VNO"}]}]
    props = {"tags": "array", "tags[]": "string", "codes": "array", "codes[].code": "string"}
    visible = {"tags": "array", "codes": "array"}
    assert to_response_rows(documents, CITY, props, visible) == [
        {"_type": CITY, "_id": "1", "tags": [], "codes": []},
    ]


def test_to_response_rows_returns_json_values():
    documents = parse_examples(f"_type: {CITY}\n_id: '1'\nblob: !!binary SGVsbG8=\nnames: !!set {{Vilnius}}\n")
    props = {"blob": "binary", "names": "array"}
    assert to_response_rows(documents, CITY, props) == [
        {"_type": CITY, "_id": "1", "blob": "SGVsbG8=", "names": ["Vilnius"]},
    ]


def test_validate_examples_reports_id_that_is_not_uuid():
    documents = [{"_type": CITY, "_id": "a/b", "name": "Vilnius"}]
    assert validate_examples(documents, MODELS) == [
        f"1 įrašas ({CITY}): _id reikšmė 'a/b' nėra UUID.",
    ]


def test_array_items_user_cannot_see_stay_hidden_in_any_value():
    props = {"tags": "array", "tags[]": "string"}
    documents = [{"_type": CITY, "_id": "1", "tags": {"value": "slaptas"}}]
    assert validate_examples(documents, {CITY: props}) == [
        f"1 įrašas ({CITY}): _id reikšmė '1' nėra UUID.",
        f"1 įrašas ({CITY}): savybės tags reikšmė {{'value': 'slaptas'}} neatitinka tipo array.",
    ]
    assert to_response_rows(documents, CITY, props, {"tags": "array"}) == [{"_type": CITY, "_id": "1", "tags": []}]


def test_validate_examples_accepts_null_containers_and_checks_set_items():
    props = {"address.city": "string", "tags": "array", "tags[]": "integer"}
    documents = parse_examples(
        f"_type: {CITY}\naddress: null\ntags: null\n---\n_type: {CITY}\ntags: !!set {{Vilnius: null}}\n"
    )
    assert validate_examples(documents, {CITY: props}) == [
        f"2 įrašas ({CITY}): savybės tags[] reikšmė 'Vilnius' neatitinka tipo integer.",
    ]


def test_to_response_rows_hides_values_of_wrong_shape():
    props = {
        "details": "object",
        "details.secret": "string",
        "codes": "array",
        "codes[].secret": "string",
        "codes[].code": "string",
        "country": "ref",
    }
    visible = {"details": "object", "codes": "array", "codes[].code": "string", "country": "ref"}
    documents = [
        {
            "_type": CITY,
            "_id": "1",
            "details": [{"secret": "Slaptas"}],
            "codes": {"secret": "Slaptas"},
            "country": "Slaptas",
        }
    ]
    assert to_response_rows(documents, CITY, props, visible) == [
        {"_type": CITY, "_id": "1", "details": None, "codes": None, "country": None},
    ]
