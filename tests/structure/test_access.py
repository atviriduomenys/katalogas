import vitrina.structure.access as access
from vitrina.structure.models import Metadata

NAMES = ["UNDEFINED", "PRIVATE", "PROTECTED", "PACKAGE", "PUBLIC", "VISIBILITY_PUBLIC", "OPEN"]


def test_access_constants_match_metadata():
    for name in NAMES:
        assert getattr(access, name) == getattr(Metadata, name), name


def test_access_module_does_not_import_metadata():
    assert not hasattr(access, "Metadata")
