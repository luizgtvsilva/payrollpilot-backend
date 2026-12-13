from decimal import Decimal

import pytest

from payrollpilot.corrections import REASON_MAX, apply_fix, fix_kind, note_reason, same_value
from payrollpilot.fields import FIELD_TYPES
from payrollpilot.values import parse

FORMATS = {"money": "whole numbers", "date": "DD/MM/YYYY"}  # a co-andes CSV


def row(**cells):
    return {field: parse(FIELD_TYPES[field], cell, FORMATS.get(FIELD_TYPES[field])) for field, cell in cells.items()}


@pytest.mark.parametrize("field, before, after, expected", [
    ("overtime", row(overtime="500000", bonus=""), row(overtime="", bonus="500000"), ("moved_column", "bonus")),
    ("base_salary", row(base_salary="42000000"), row(base_salary="4200000"), ("scaled_power_of_10", "0.1")),
    ("base_salary", row(base_salary="42000"), row(base_salary="4200000"), ("scaled_power_of_10", "100")),
    ("base_salary", row(base_salary="2400000"), row(base_salary="4200000"), ("digits_swapped", None)),
    ("national_id", row(national_id="1023456789"), row(national_id="1032456789"), ("digits_swapped", None)),
    ("start_date", row(start_date="03/12/2020"), row(start_date="12/03/2020"), ("day_month_swapped", None)),
    ("base_salary", row(base_salary="4200000"), row(base_salary="4300000"), ("other", None)),
    ("base_salary", row(base_salary="4200000"), row(base_salary=""), ("other", None)),
])
def test_the_first_matching_fix_kind_wins(field, before, after, expected):
    assert fix_kind(field, before, after) == expected


@pytest.mark.parametrize("kind, detail, current, expected", [
    ("scaled_power_of_10", "0.1", parse("money", "79570000", "whole numbers"), "7,957,000"),
    ("scaled_power_of_10", "100", parse("money", "2345.67", "decimal point"), "234,567"),
    ("day_month_swapped", None, parse("date", "2020-12-03", "YYYY-MM-DD"), "2020-03-12"),
    ("day_month_swapped", None, parse("date", "2020-03-31", "YYYY-MM-DD"), None),  # 31 is not a month
    ("moved_column", "bonus", parse("money", "500000", None), None),
    ("digits_swapped", None, parse("money", "500000", None), None),
    ("scaled_power_of_10", "0.1", None, None),
])
def test_apply_fix_gives_a_value_for_scales_and_date_swaps_only(kind, detail, current, expected):
    assert apply_fix(kind, detail, current) == expected


@pytest.mark.parametrize("text, reason", [
    ("Salary is outside the range.\nReason: agreed with HR", "agreed with HR"),
    ("Salary is outside the range.\nReason:\n  agreed with HR  ", "agreed with HR"),
    ("x\nreason: lower case marker", "lower case marker"),
    ("Salary is outside the range.\nReason: ", None),
    ("my own note", None),
    (None, None),
    ("x\nReason: " + "a" * 600, "a" * REASON_MAX),
])
def test_the_reason_is_the_text_after_the_last_marker(text, reason):
    assert note_reason(text) == reason


def test_same_value_compares_parsed_values_and_the_text_of_bad_cells():
    assert same_value(parse("money", "4.200.000", "decimal comma"), parse("money", 4200000, "number cells"))
    assert same_value(parse("date", "abc", None), parse("date", "abc", None))
    assert not same_value(parse("date", "abc", None), parse("date", "abd", None))
    assert same_value(None, parse("money", "", None))  # an unmapped cell and an empty cell
