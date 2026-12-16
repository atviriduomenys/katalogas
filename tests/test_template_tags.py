from datetime import date

from vitrina.templatetags.util_tags import parse_date_value


class TestParseDateValue:
    def test_parses_date(self):
        result = parse_date_value("2026-12-09")
        assert result == date(2026, 12, 9)

    def test_parses_datetime(self):
        result = parse_date_value("2026-12-09T10:30:00+02:00")
        assert result == date(2026, 12, 9)

    def test_parses_utc_datetime(self):
        result = parse_date_value("2026-12-09T08:30:00Z")
        assert result == date(2026, 12, 9)

    def test_invalid_date_returns_none(self):
        assert parse_date_value("invalid") is None

    def test_empty_value_returns_none(self):
        assert parse_date_value("") is None
