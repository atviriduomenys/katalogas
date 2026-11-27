"""The expression text the adapter writes: `canonical_expression` is `spinta.spyna.unparse` of the parse."""

import pytest
from spinta import spyna

from vitrina.structure import spinta as adapter


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('"ACTIVE"', "'ACTIVE'"),
        ('status = "active"', "status='active'"),
        ("cast()", "cast()"),
        ("body()", "body()"),
        ("http(body: xml)", "http(body: xml)"),
        ("-a+b*c", "-a + b * c"),
        ("a=1&b!=2|c<3", "a=1&b!=2|c<3"),
        ('[1, 2.5, "x"]', "[1, 2.5, 'x']"),
        ("a.b(1)", "a.b(1)"),
        ('"it s"', "'it s'"),
        ("", ""),
        (None, ""),
    ],
)
def test_canonical_expression_writes_the_expression_as_spinta_does(value, expected):
    assert adapter.canonical_expression(value) == expected


@pytest.mark.parametrize(
    "value",
    ['"ACTIVE"', 'status = "active"', "cast()", "wsdl(rc_wsdl)", "Get.GetPort.GetPort.GetData", "(a + 1) * 2"],
)
def test_canonical_expression_is_spinta_unparse(value):
    assert adapter.canonical_expression(value) == spyna.unparse(spyna.parse(value))


def test_canonical_expression_keeps_a_value_that_does_not_parse():
    assert adapter.canonical_expression('it"s') == 'it"s'


def test_canonical_expression_is_idempotent():
    once = adapter.canonical_expression('status = "active"')

    assert adapter.canonical_expression(once) == once


def test_parse_expression_is_spinta_parse():
    assert adapter.parse_expression('status = "active"') == spyna.parse('status = "active"')
    assert adapter.parse_expression("") is None
