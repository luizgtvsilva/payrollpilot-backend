from datetime import date, time, timedelta

import pytest

from payrollpilot.fields import ACCEPTS, DESCRIPTIONS, TARGETS
from payrollpilot.masking import ColumnProfile, mask_cell, profile_column


@pytest.mark.parametrize("raw, masked", [
    ("Maria Silva", "Aaaaa Aaaaa"),
    ("E-10234", "A-99999"),
    ("IT60 X054 2811 1010 0000 0123 456", "AA99 A999 9999 9999 9999 9999 999"),
    ("4.500,00", "9.999,99"),
    ("Andrés Núñez", "Aaaaaa Aaaaa"),
    ("a€b\tc", "a*a*a"),  # outside KEEP: a placeholder, so the mask fails closed
    (None, ""),
    (2345.67, "9999.99"),
    (date(2019, 3, 14), "9999-99-99"),
])
def test_mask_keeps_the_shape_only(raw, masked):
    assert mask_cell(raw) == masked


def test_profile_of_csv_dates():
    assert profile_column(["14/03/2019", "02/11/2020", "", "30/01/2021"]) == ColumnProfile(
        kind="date", format="DD/MM/YYYY", empty_share=0.25, distinct=3, length=(10, 10),
    )


def test_profile_of_typed_cells():
    assert profile_column([2345.67, 1900.0]).format == "number cells"
    assert (profile_column([date(2019, 3, 14), None]).kind, profile_column([date(2019, 3, 14)]).format) == (
        "date", "date cells",
    )


def test_number_formats():
    assert profile_column(["4.500,00", "12,50"]).format == "decimal comma"
    assert profile_column(["2345.67"]).format == "decimal point"
    assert profile_column(["0012345678", "123"]).format == "digits, leading zeros"
    assert profile_column(["2345000", "1800000"]) == ColumnProfile("number", "whole numbers", 0.0, 2, (7, 7))


def test_time_and_duration_cells_are_text():
    # openpyxl reads time and duration cells as time and timedelta: every cell type needs a kind (final review I1).
    assert profile_column([time(8, 30), timedelta(hours=8)]) == ColumnProfile("text", None, 0.0, 2, (7, 8))


def test_text_and_empty_columns():
    assert profile_column(["AH", "CC", "AH"]) == ColumnProfile("text", None, 0.0, 2, (2, 2))
    assert profile_column([None, " "]) == ColumnProfile("empty", None, 1.0, 0, None)


def test_profile_holds_no_cell_value():
    values = ["2345000", "1800000", "9000000"]
    assert [value for value in values if value in repr(profile_column(values))] == []


def test_every_target_has_kinds_and_a_description():
    assert set(ACCEPTS) == set(DESCRIPTIONS) == set(TARGETS)
