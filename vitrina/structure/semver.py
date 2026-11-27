"""The `major.minor.patch` number of a Version (spec 5.1)."""

import re
from typing import NamedTuple

# The largest value of the integer columns that hold the numbers.
MAX_PART = 2**31 - 1

# Decided: leading zeros are rejected (SemVer 2.0.0, item 2), so `01.2.3` is invalid. Pre-release and build parts are rejected.
_PART = r"(?:0|[1-9][0-9]*)"
_NUMBER = re.compile(rf"({_PART})\.({_PART})\.({_PART})")


class InvalidVersionNumber(ValueError):
    """Raised when a text is not three integers `major.minor.patch`."""


class VersionNumber(NamedTuple):
    major: int
    minor: int
    patch: int

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


def parse_version_number(text: str) -> VersionNumber:
    """Parse `major.minor.patch` with ASCII digits only. Whitespace, signs and pre-release or build parts are not accepted."""
    match = _NUMBER.fullmatch(text)
    if match is None:
        raise InvalidVersionNumber(f"{text!r} is not a version number `major.minor.patch`.")
    number = VersionNumber(*(int(part) for part in match.groups()))
    if max(number) > MAX_PART:
        raise InvalidVersionNumber(f"{text!r} has a part above {MAX_PART}.")
    return number
