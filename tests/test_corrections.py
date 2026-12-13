from payrollpilot.checks import SEVERITY, Finding
from payrollpilot.corrections import Correction, compare_rounds, confirmed_leavers
from payrollpilot.snapshot import read_snapshot

HEADER = ["Id", "Salary", "Bonus", "Bank"]
MAPPING = {"id": "employee_id", "salary": "base_salary", "bonus": "bonus", "bank": "bank_account"}


def snap(*rows):
    return read_snapshot([HEADER, *[list(row) for row in rows]], 0, MAPPING, {})


def finding(check, employee_id, field=None, level="row"):
    return Finding(check, SEVERITY[check], level, field=field, employee_id=employee_id)


BEFORE = snap(("E1", "42000000", "", "111"), ("E2", "3000000", "500000", "222"), ("E3", "3100000", "", "333"))


def test_fixed_kept_and_changed_outside_the_highlights():
    findings = [finding("change_above", "E1", "base_salary"), finding("outside_history", "E1", "base_salary"),
                finding("outside_history", "E3", "base_salary")]
    after = snap(("E1", "4200000", "", "111"), ("E2", "3000000", "500000", "999"), ("E3", "3100000", "", "333"))
    notes = {(3, 1): "Salary is outside the range.\nReason: agreed with HR"}  # E3's salary cell
    assert compare_rounds(BEFORE, findings, after, notes, derived=True) == [
        Correction("E1", "base_salary", "change_above", "fixed", "scaled_power_of_10", "0.1", "42000000", "4200000"),
        Correction("E2", "bank_account", "none", "fixed", "other", None, "222", "999"),
        Correction("E3", "base_salary", "outside_history", "kept", original="3100000", new="3100000",
                   reason="agreed with HR"),
    ]


def test_leaver_and_joiner_rows():
    findings = [finding("possible_leaver", "E4"), finding("possible_leaver", "E5"), finding("new_joiner", "E3")]
    after = snap(("E1", "42000000", "", "111"), ("E2", "3000000", "500000", "222"), ("E5", "2900000", "", "555"))
    notes = {(3, 0): "Employee E5 is not in the file.\nReason: rehired"}
    assert compare_rounds(BEFORE, findings, after, notes, derived=True) == [
        Correction("E3", None, "new_joiner", "removed"),
        Correction("E4", None, "possible_leaver", "removed"),
        Correction("E5", None, "possible_leaver", "kept", reason="rehired"),
    ]


def test_a_file_that_is_not_the_copy_does_not_confirm_a_leaver():
    assert compare_rounds(BEFORE, [finding("possible_leaver", "E4")], BEFORE, {}, derived=False) == []
    assert confirmed_leavers(["E4"], [], BEFORE, derived=False) == []
    assert confirmed_leavers(["E4"], [], BEFORE, derived=True) == ["E4"]
    assert confirmed_leavers([], ["E4", "E1"], BEFORE, derived=False) == ["E4"]  # E1 is back in the file


def test_a_column_issue_records_changed_cells_only():
    findings = [finding("type_format", None, "bank_account", level="column")]
    after = snap(("E1", "42000000", "", "111"), ("E2", "3000000", "500000", "2220"), ("E3", "3100000", "", "333"))
    assert compare_rounds(BEFORE, findings, after, {}, derived=True) == [
        Correction("E2", "bank_account", "type_format", "fixed", "other", None, "222", "2220"),
    ]


def test_row_order_does_not_matter_and_duplicate_rows_give_no_correction():
    findings = [finding("duplicate_row", "E2", "employee_id"), finding("change_above", "E1", "base_salary")]
    after = snap(("E3", "3100000", "", "333"), ("E2", "3000000", "500000", "222"), ("E1", "4200000", "", "111"))
    assert compare_rounds(BEFORE, findings, after, {}, derived=True) == [
        Correction("E1", "base_salary", "change_above", "fixed", "scaled_power_of_10", "0.1", "42000000", "4200000"),
    ]


def test_a_retyped_number_is_kept_and_an_emptied_cell_is_fixed():
    # Review Focus 3.
    findings = [finding("outside_history", "E2", "base_salary"), finding("change_above", "E3", "base_salary")]
    after = snap(("E1", "42000000", "", "111"), ("E2", 3000000, "500000", "222"), ("E3", "", "", "333"))
    assert compare_rounds(BEFORE, findings, after, {}, derived=True) == [
        Correction("E2", "base_salary", "outside_history", "kept", original="3000000", new="3000000"),
        Correction("E3", "base_salary", "change_above", "fixed", "other", None, "3100000", ""),
    ]


def test_a_deleted_row_with_several_flags_gives_one_removed_by_the_strongest_check():
    findings = [finding("outside_history", "E1", "bonus"), finding("new_joiner", "E1"),
                finding("type_format", "E1", "base_salary"), finding("change_above", "E1", "bank_account")]
    after = snap(("E2", "3000000", "500000", "222"), ("E3", "3100000", "", "333"))
    assert compare_rounds(BEFORE, findings, after, {}, derived=True) == [
        Correction("E1", None, "type_format", "removed"),
    ]
    findings = [finding("outside_history", "E1", "bonus"), finding("change_above", "E1", "base_salary")]
    assert compare_rounds(BEFORE, findings, after, {}, derived=True) == [
        Correction("E1", None, "change_above", "removed"),
    ]
