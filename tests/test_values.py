# tests/test_values.py
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

from payrollpilot.fields import FIELD_TYPES, FIELDS, STANDING, THIS_CYCLE
from payrollpilot.values import Parsed, amount_text, parse, parse_stored, stored_text, typed_cell


def test_every_field_has_a_type_and_one_kind():
    assert set(FIELD_TYPES) == set(FIELDS)
    assert STANDING | THIS_CYCLE | {"employee_id", "effective_date"} == set(FIELDS)


@pytest.mark.parametrize("cell, column_format, value", [
    (4200.0, "number cells", Decimal("4200")),
    (1800000, "number cells", Decimal("1800000")),
    ("2.345,67", "decimal comma", Decimal("2345.67")),
    ("2,345.67", "decimal point", Decimal("2345.67")),
    ("1.800.000", "whole numbers", Decimal("1800000")),
    ("$ 1.800.000", "whole numbers", Decimal("1800000")),
    ("€ 2.345,67", "decimal comma", Decimal("2345.67")),
    ("", "whole numbers", None),
    (None, None, None),
])
def test_amounts_parse_by_column_format(cell, column_format, value):
    parsed = parse("money", cell, column_format)
    assert (parsed.ok, parsed.value) == (True, value)


@pytest.mark.parametrize("cell", ["12abc", True, time(8, 30), timedelta(hours=8), date(2026, 1, 1)])
def test_a_cell_that_is_not_an_amount_fails_without_raising(cell):
    assert parse("money", cell, "whole numbers").ok is False


@pytest.mark.parametrize("cell, value, ok", [
    (1020304050.0, "1020304050", True),
    (" EMP0001 ", "EMP0001", True),
    (12.5, None, False),
    (date(2026, 1, 1), None, False),
    (time(8, 30), None, False),
    (True, None, False),
])
def test_id_cells(cell, value, ok):
    parsed = parse("id", cell, None)
    assert parsed.ok is ok and (not ok or parsed.value == value)


def test_an_id_loses_its_spaces_and_case_like_the_validators_expect():
    assert parse("id", "it60 x054 2811 1010 0000 0123 456", None).value == "IT60X0542811101000000123456"


@pytest.mark.parametrize("cell, value", [
    (4.0, "4"), ("4", "4"), (time(8, 30), "08:30:00"), (timedelta(hours=8), "8:00:00"), (True, "True"),
    (date(2026, 1, 2), "2026-01-02"), ("  CCNL Commercio ", "CCNL Commercio"),
])
def test_text_cells_always_parse(cell, value):
    parsed = parse("text", cell, None)
    assert (parsed.ok, parsed.value) == (True, value)


@pytest.mark.parametrize("cell, column_format, value", [
    ("14/03/2019", "DD/MM/YYYY", date(2019, 3, 14)),
    ("03/14/2019", "MM/DD/YYYY", date(2019, 3, 14)),
    ("05/03/2019", "DD/MM/YYYY or MM/DD/YYYY", date(2019, 3, 5)),  # day first (R11)
    ("2019-03-14", "YYYY-MM-DD", date(2019, 3, 14)),
    ("2019-03-14", None, date(2019, 3, 14)),
    (datetime(2019, 3, 14, 0, 0), "date cells", date(2019, 3, 14)),
])
def test_dates(cell, column_format, value):
    parsed = parse("date", cell, column_format)
    assert (parsed.ok, parsed.value) == (True, value)


@pytest.mark.parametrize("cell", ["31/02/2020", "14/03/19", 43831, time(8, 30)])
def test_a_date_that_does_not_exist_or_is_not_a_date_fails(cell):
    assert parse("date", cell, "DD/MM/YYYY").ok is False


def test_stored_values_equal_typed_cells():
    assert parse_stored("base_salary", "4200.00").value == parse("money", 4200.0, "number cells").value
    assert parse_stored("weekly_hours", "40").value == parse("hours", 40, "number cells").value
    assert parse_stored("national_id", "1020304050").value == parse("id", 1020304050.0, None).value
    assert parse_stored("start_date", "2019-03-14").value == parse("date", datetime(2019, 3, 14), None).value
    assert parse_stored("bonus", None) == parse("money", None, None)


def test_amount_text():
    assert (amount_text(Decimal("18000000")), amount_text(Decimal("2345.67"))) == ("18,000,000", "2,345.67")
    assert amount_text(Decimal("1650.00")) == "1,650"


@pytest.mark.parametrize("cell, column_format, value", [
    ("03-14-2019", "MM-DD-YYYY", date(2019, 3, 14)),
    ("03.04.2019", "MM.DD.YYYY", date(2019, 3, 4)),
    ("2019/03/14", "YYYY/MM/DD", date(2019, 3, 14)),
    ("2019-03-14", "date cells", date(2019, 3, 14)),
])
def test_dates_follow_the_separator_of_the_profile_format(cell, column_format, value):
    parsed = parse("date", cell, column_format)
    assert (parsed.ok, parsed.value) == (True, value)


def test_amount_text_of_a_huge_amount():
    assert amount_text(Decimal("1" + "0" * 29)) == "100,000,000,000,000,000,000,000,000,000"
    assert amount_text(parse("money", "1" * 40, "whole numbers").value) == f"{int('1' * 40):,}"


def test_workbook_float_noise_rounds_to_cents():
    assert parse("money", 3850.0000000000005, "number cells") == Parsed(Decimal("3850.00"), True, "3850.0000000000005")
    assert parse("hours", "37,5000001", "decimal comma").value == Decimal("37.50")


def test_two_decimals_and_whole_amounts_keep_their_form():
    assert str(parse("money", "2345.67", "decimal point").value) == "2345.67"
    assert str(parse("money", "4200000", "whole numbers").value) == "4200000"


@pytest.mark.parametrize("field, cell, column_format, stored", [
    ("base_salary", "4.200.000", "decimal comma", "4200000"),
    ("base_salary", 2345.67, "number cells", "2345.67"),
    ("start_date", "15/03/2020", "DD/MM/YYYY", "2020-03-15"),
    ("bank_account", "it60 x054", None, "IT60X054"),
    ("level", 4.0, None, "4"),
    ("bonus", "", None, None),
])
def test_stored_text_is_the_baseline_form(field, cell, column_format, stored):
    parsed = parse(FIELD_TYPES[field], cell, column_format)
    assert stored_text(parsed) == stored
    assert parse_stored(field, stored).value == parsed.value


@pytest.mark.parametrize("field, text, cell", [
    ("start_date", "2020-03-15", date(2020, 3, 15)),
    ("base_salary", "2345.67", Decimal("2345.67")),
    ("weekly_hours", "42", Decimal("42")),
    ("bank_account", "0123456789", "0123456789"),
    ("bonus", None, None),
])
def test_typed_cell_gives_excel_types_for_the_stored_form(field, text, cell):
    assert typed_cell(field, text) == cell


def test_a_huge_amount_with_decimals_keeps_its_value_rounded_to_cents():
    assert parse("money", "1" * 30 + ".126", "decimal point").value == Decimal("1" * 30 + ".13")
    assert parse("money", 1e30 + 0.5, "number cells").ok is True
