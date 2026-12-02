from __future__ import annotations

from pathlib import Path

import pytest
from spinta.lib import Spinta

from vitrina.structure import spinta as adapter

FIXTURES = Path(__file__).parent / "spinta_adapter"
PROVIDER = "datasets/gov/adapter/provider"
CONSUMER = "datasets/gov/adapter/consumer"


def _read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_version_is_the_running_spinta_version():
    assert adapter.version() == Spinta().version


def test_copy_reads_csv_to_simple():
    doc = adapter.copy(_read("provider.csv"), "csv")

    assert set(doc["model"]) == {f"{PROVIDER}/Region"}
    assert set(doc["property"]) == {f"{PROVIDER}/Region/id", f"{PROVIDER}/Region/name"}


def test_copy_writes_simple_as_csv_that_reads_back():
    doc = adapter.copy(_read("provider.csv"), "csv")

    text = adapter.copy(doc, "csv")

    assert isinstance(text, bytes)
    assert set(adapter.copy(text, "csv")["model"]) == set(doc["model"])


def test_copy_include_keeps_only_what_the_references_need():
    provider = adapter.copy(_read("provider.csv"), "csv")
    consumer = adapter.copy(_read("consumer.csv"), "csv")

    linked = adapter.copy(consumer, "simple", include=[provider])

    assert set(linked["model"]) == {f"{CONSUMER}/Office", f"{PROVIDER}/Region"}
    assert f"{PROVIDER}/Region/name" not in linked["property"]


SHACL = Path(__file__).parent / "shacl" / "dcat-ap-3.0.1"


def test_rdf_to_csv_gives_the_csv_of_the_shacl_shapes():
    doc = adapter.copy(adapter.rdf_to_csv((SHACL / "shapes.ttl").read_bytes()), "csv")

    assert "dcat/Catalog" in doc["model"]
    assert "dcat/Catalog/applicable_legislation" in doc["property"]


def test_rdf_to_csv_does_not_use_the_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network call")

    monkeypatch.setattr("socket.socket.connect", refuse)

    assert adapter.rdf_to_csv((SHACL / "shapes.ttl").read_bytes())


def test_rdf_to_csv_raises_on_bad_turtle():
    with pytest.raises(Exception, match="Bad syntax"):
        adapter.rdf_to_csv(b"@prefix ex: <http://x/> .\nex:a ex:b \n")


def test_rdf_to_csv_removes_its_temporary_folder(monkeypatch):
    folders: list[Path] = []
    real = adapter.tempfile.TemporaryDirectory

    def remember(*args, **kwargs):
        folder = real(*args, **kwargs)
        folders.append(Path(folder.name))
        return folder

    monkeypatch.setattr(adapter.tempfile, "TemporaryDirectory", remember)

    with pytest.raises(Exception):
        adapter.rdf_to_csv(b"not turtle at all {")

    assert folders and not folders[0].exists()


def test_copy_passes_a_read_error_to_on_error():
    broken = _read("provider.csv") + b"x,y\n"
    errors: list[tuple[str, bool]] = []

    doc = adapter.copy(broken, "csv", on_error=lambda error, raised: errors.append((error["code"], raised)))

    assert isinstance(doc, dict)
    assert errors == [("TabularManifestError", True)]


def test_check_clean_document_has_no_errors():
    assert adapter.check(adapter.copy(_read("provider.csv"), "csv")) == []


def test_check_reports_an_unresolved_reference():
    consumer = adapter.copy(_read("consumer.csv"), "csv")

    errors = adapter.check(consumer)

    assert [error["code"] for error in errors] == ["UnresolvedReference"]


def test_check_strict_references_false_makes_it_a_warning():
    consumer = adapter.copy(_read("consumer.csv"), "csv")

    errors = adapter.check(consumer, strict_references=False)

    assert [error["severity"] for error in errors] == ["warning"]


class _Recorder:
    """A stand-in for `Spinta` that records each call."""

    version = "0.0.0-test"

    def __init__(self, result=None):
        self.result = result
        self.calls: list[tuple[str, tuple, dict]] = []

    def copy(self, *args, **kwargs):
        self.calls.append(("copy", args, kwargs))
        return self.result

    def check(self, *args, **kwargs):
        self.calls.append(("check", args, kwargs))
        return self.result


@pytest.fixture
def recorder(monkeypatch):
    fake = _Recorder(result=["sentinel"])
    monkeypatch.setattr(adapter, "_spinta", fake)
    return fake


def test_version_reads_the_instance(recorder):
    assert adapter.version() == "0.0.0-test"


def test_copy_forwards_arguments(recorder):
    def on_error(error, raised):
        pass

    result = adapter.copy("doc", "csv", implied=True, on_error=on_error)

    assert result == ["sentinel"]
    assert recorder.calls == [("copy", ("doc", "csv"), {"implied": True, "on_error": on_error})]


def test_copy_forwards_no_format(recorder):
    adapter.copy("doc")

    assert recorder.calls == [("copy", ("doc", None), {})]


def test_check_forwards_arguments(recorder):
    result = adapter.check("doc", strict_references=False, code="UnresolvedReference")

    assert result == ["sentinel"]
    assert recorder.calls == [("check", ("doc",), {"strict_references": False, "code": "UnresolvedReference"})]


def test_export_writes_a_document_with_errors():
    consumer = adapter.copy(_read("consumer.csv"), "csv")
    assert [error["code"] for error in adapter.check(consumer)] == ["UnresolvedReference"]

    assert isinstance(adapter.export(consumer, "csv"), bytes)


def test_export_returns_none_when_spinta_cannot_write_a_table():
    doc = adapter.copy(_read("provider.csv"), "csv")
    next(iter(doc["property"].values()))["given"]["type"] = "nosuchtype"

    assert adapter.export(doc, "csv") is None
