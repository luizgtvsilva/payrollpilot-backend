from dataclasses import asdict
from datetime import date
from decimal import Decimal

from payrollpilot.demo_files import ANDES_HEADERS, LUMEN_HEADERS, payroll_file
from payrollpilot.gateway import column_profiles, data_rows
from payrollpilot.masking import profile_column
from payrollpilot.matching import clean_header, find_header_row, fingerprint_entries
from payrollpilot.seed import BASELINE_PERIOD, cycle_rows, employees_of
from payrollpilot.snapshot import Stats, baseline_from, compare, monthly_history, read_snapshot, value_stats
from payrollpilot.tables import read_rows

DEC = date(2026, 12, 1)


def demo_snapshot(client_id, rows):
    headers = {"co-andes": ANDES_HEADERS, "it-lumen": LUMEN_HEADERS}[client_id]
    data, file_format = payroll_file(client_id, rows, DEC)
    table = read_rows(data, file_format, None)
    header_row = find_header_row(table, [])
    entries = fingerprint_entries(table[header_row])
    profiles = {e: asdict(p) for e, p in column_profiles(data_rows(table, header_row), entries).items()}
    return read_snapshot(table, header_row, {clean_header(h): f for f, h in headers.items()}, profiles)


def test_a_clean_file_has_no_change_against_its_baseline():
    # Review Focus 1: typed workbook cells (it-lumen) and CSV text (co-andes) equal the stored strings.
    for client_id in ("co-andes", "it-lumen"):
        baseline = baseline_from({BASELINE_PERIOD: cycle_rows(client_id, BASELINE_PERIOD)})
        comparison = compare(demo_snapshot(client_id, cycle_rows(client_id, DEC)), baseline)
        assert (comparison.changes, comparison.joiners, comparison.possible_leavers) == ([], {}, [])
        assert len(comparison.known) == 20


def test_joiners_leavers_duplicates_and_changes():
    stored = [{"employee_id": "E1", "base_salary": "100"}, {"employee_id": "E2", "base_salary": "200"}]
    rows = [["employee_id", "base_salary"], ["E1", "150"], ["E3", "300"], ["E3", "300"], ["", "1"], [None, None]]
    profiles = {e: asdict(profile_column([r[i] for r in rows[1:]])) for i, e in enumerate(["employee id", "base salary"])}
    snapshot = read_snapshot(rows, 0, {"employee id": "employee_id", "base salary": "base_salary"}, profiles)
    comparison = compare(snapshot, baseline_from({BASELINE_PERIOD: stored}))
    assert [r.row for r in snapshot.rows] == [1, 2, 3, 4]  # the blank row 5 is left out
    assert (list(comparison.known), list(comparison.joiners), comparison.possible_leavers) == (["E1"], ["E3"], ["E2"])
    assert [r.row for r in comparison.duplicates] == [3]
    assert [(c.employee_id, c.field, c.old.value, c.new.value) for c in comparison.changes] == [
        ("E1", "base_salary", Decimal("100"), Decimal("150")),
    ]


def test_an_iban_printed_in_groups_is_not_a_change():
    stored = [{"employee_id": "E1", "bank_account": "IT60X0542811101000000123456"}]
    rows = [["employee_id", "bank_account"], ["E1", "IT60 X054 2811 1010 0000 0123 456"]]
    profiles = {"employee id": asdict(profile_column(["E1"])), "bank account": asdict(profile_column([rows[1][1]]))}
    snapshot = read_snapshot(rows, 0, {"employee id": "employee_id", "bank account": "bank_account"}, profiles)
    assert compare(snapshot, baseline_from({BASELINE_PERIOD: stored})).changes == []


def test_an_empty_standing_cell_is_not_a_change():
    stored = [{"employee_id": "E1", "weekly_hours": "40"}]
    rows = [["employee_id", "weekly_hours"], ["E1", ""]]
    profiles = {"employee id": asdict(profile_column(["E1"])), "weekly hours": asdict(profile_column([""]))}
    snapshot = read_snapshot(rows, 0, {"employee id": "employee_id", "weekly hours": "weekly_hours"}, profiles)
    assert compare(snapshot, baseline_from({BASELINE_PERIOD: stored})).changes == []


def test_the_baseline_is_the_latest_cycle_and_history_holds_every_cycle():
    baseline = baseline_from({
        date(2026, 10, 1): [{"employee_id": "E1", "base_salary": "90"}],
        date(2026, 11, 1): [{"employee_id": "E1", "base_salary": "100"}],
    })
    assert baseline.period == date(2026, 11, 1)
    assert baseline.employees["E1"]["base_salary"].value == Decimal("100")
    assert sorted(baseline.history["base_salary"]) == [Decimal("90"), Decimal("100")]
    assert baseline_from({}).period is None


def test_without_a_baseline_nothing_is_compared():
    rows = [["employee_id"], ["E1"]]
    snapshot = read_snapshot(rows, 0, {"employee id": "employee_id"}, {"employee id": asdict(profile_column(["E1"]))})
    comparison = compare(snapshot, baseline_from({}))
    assert (comparison.known, comparison.joiners, comparison.possible_leavers) == ({}, {}, [])


def test_demo_files_carry_this_cycle_columns_and_accept_rows_without_pay():
    data, _ = payroll_file("co-andes", cycle_rows("co-andes", DEC), DEC)
    assert "Bonificación" in data.decode("utf-8-sig").splitlines()[0]
    payroll_file("it-lumen", employees_of("it-lumen"), DEC)  # no KeyError


def test_value_stats_counts_and_takes_the_middle():
    assert value_stats([Decimal("3"), Decimal("1"), Decimal("10"), Decimal("2")]) == Stats(
        4, Decimal("2.5"), Decimal("1"), Decimal("10"))
    assert value_stats([]) is None


def test_monthly_history_has_every_numeric_field_by_month():
    october, november = date(2026, 10, 1), date(2026, 11, 1)
    history = monthly_history({
        october: [{"employee_id": "E1", "base_salary": "1000", "bonus": "50.5"},
                  {"employee_id": "E2", "base_salary": "3000"}],
        november: [{"employee_id": "E1", "base_salary": "1000"}],
    })
    assert list(history) == ["base_salary", "weekly_hours", "bonus", "overtime", "expenses"]
    assert history["base_salary"] == [
        (october, Stats(2, Decimal("2000"), Decimal("1000"), Decimal("3000"))),
        (november, Stats(1, Decimal("1000"), Decimal("1000"), Decimal("1000"))),
    ]
    assert history["bonus"] == [(october, Stats(1, Decimal("50.5"), Decimal("50.5"), Decimal("50.5")))]
    assert history["weekly_hours"] == history["overtime"] == history["expenses"] == []
