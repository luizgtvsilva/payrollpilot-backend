import pytest

from payrollpilot.checks import SEVERITY, Finding
from payrollpilot.messages import COLUMN_TEXTS, PROBLEMS, ROW_TEXTS, message, suggestion_text

HEADERS = {"base_salary": "Ret. mensual", "bank_account": "Número de cuenta", "start_date": "Fecha de ingreso",
           "national_id": "Cédula", "employee_id": "Código empleado"}


def row(check, field=None, **values):
    return Finding(check, SEVERITY[check], "row", field=field, employee_id="EMP0003", values=values)


def column(check, field, hint=None, **values):
    return Finding(check, SEVERITY[check], "column", field=field, values=values, hint=hint)


@pytest.mark.parametrize("finding, text", [
    (row("required_value", "national_id"), "Cédula is empty. Every employee needs it."),
    (row("type_format", "start_date", value="31/02/2020", kind="date"),
     "'31/02/2020' in Fecha de ingreso is not a valid date."),
    (row("duplicate_row", "employee_id"), "Employee EMP0003 is in the file more than once."),
    (row("invalid_national_id", "national_id", value="12AB"), "'12AB' in Cédula is not a valid national ID."),
    (row("invalid_bank_account", "bank_account", value="12-34"),
     "'12-34' in Número de cuenta is not a valid bank account."),
    (row("critical_change", "bank_account", old="4512345678", new="4598765432"),
     "Número de cuenta changed from '4512345678' to '4598765432'. A second specialist must approve this change."),
    (row("joiner_id_clash", "national_id", existing="EMP0002"),
     "New employee EMP0003 has the national ID of employee EMP0002. Check the employee ID."),
    (row("joiner_incomplete", "start_date"), "New employee EMP0003 has no Fecha de ingreso. A new employee needs it."),
    (row("new_joiner"), "New employee EMP0003. Keep the row to confirm the new employee."),
    (row("possible_leaver", "employee_id"), "Employee EMP0003 is not in the file. Did this person leave?"),
    (row("outside_history", "base_salary", value="18,000,000", low="1,400,800", high="10,800,000"),
     "Ret. mensual 18,000,000 is outside the usual range of this client, 1,400,800 to 10,800,000."),
    (row("change_above", "base_salary", old="1,800,000", new="18,000,000", change="900", limit="25"),
     "Ret. mensual changed from 1,800,000 to 18,000,000: 900%, more than 25%."),
    (row("below_minimum", "base_salary", value="1,000,000", minimum="1,750,000", basis="Colombia"),
     "Ret. mensual 1,000,000 is below the minimum of 1,750,000 for Colombia."),
    (Finding("same_as_last_cycle", "warning", "file", hint="SAME_AS_LAST_CYCLE"),
     "Every this-cycle amount equals the last approved cycle. Is this the file of the last cycle?"),
    (column("required_column", "bank_code"), "No column is mapped to bank_code. Every employee needs it."),
    (column("unknown_ids", "employee_id", count="18", total="20", share="90"),
     "18 of 20 employee IDs in Código empleado are not in the last approved cycle. Is this the right column, or the"
     " right file? One cause is likely: a wrong mapping, a wrong unit or the wrong file."),
    (column("column_range", "base_salary", "SHIFTED_COLUMN", median="1,800", usual="1,800,000", ratio="0.00",
            neighbour="weekly_hours"),
     "The median of Ret. mensual is 1,800, 0.00 times the usual median of 1,800,000. The values fit the usual range"
     " of weekly_hours. The columns may be shifted."),
    (column("possible_leaver", "employee_id", count="7", total="20", share="35"),
     "7 of 20 employees of the last approved cycle are not in the file. Is the file complete? One cause is likely: a"
     " wrong mapping, a wrong unit or the wrong file."),
    (column("type_format", "start_date", "LOOKS_LIKE_MONEY", count="5", total="10", share="50"),
     "5 of 10 rows (50%) in Fecha de ingreso have this problem: values that are not valid. The values look like"
     " amounts."),
])
def test_each_finding_has_its_exact_text(finding, text):
    assert message(finding, HEADERS) == text


def test_every_check_has_a_template():
    assert set(SEVERITY) == set(ROW_TEXTS) | set(COLUMN_TEXTS)
    # every row check can fold into a column issue, except the file-level one
    assert set(ROW_TEXTS) - {"same_as_last_cycle"} <= set(PROBLEMS) | set(COLUMN_TEXTS)


@pytest.mark.parametrize("suggestion, text", [
    ({"kind": "scaled_power_of_10", "period": "2026-12-01", "detail": "0.1", "value": "7,957,000"},
     "Same as December 2026: the value was 10 times too large. Suggested value: 7,957,000."),
    ({"kind": "scaled_power_of_10", "period": "2027-03-01", "detail": "100"},
     "Same as March 2027: the value was 100 times too small."),
    ({"kind": "day_month_swapped", "period": "2026-12-01", "value": "2020-03-12"},
     "Same as December 2026: the day and the month were swapped. Suggested value: 2020-03-12."),
    ({"kind": "moved_column", "period": "2026-12-01", "detail": "bonus"},
     "Same as December 2026: the value belonged in Bonificación."),
    ({"kind": "digits_swapped", "period": "2026-12-01"}, "Same as December 2026: two digits were swapped."),
    ({"kind": "other", "period": "2026-12-01"}, "Same as December 2026: the value was corrected by hand."),
])
def test_suggestion_texts(suggestion, text):
    assert suggestion_text(suggestion, {"bonus": "Bonificación"}) == text


def test_the_copy_note_texts():
    from payrollpilot.messages import cell_note, column_note, leaver_note

    assert cell_note(["a", "b"], None) == (
        "a\n\nb\n\nTo fix it, edit the cell. To keep the value, leave it and write why after 'Reason:'.\nReason: "
    )
    assert cell_note(["a"], "why").endswith("\nReason: why")
    assert column_note(["a"]) == "a\n\nFix the column in the file, or re-map the column in PayrollPilot."
    assert leaver_note("a") == (
        "a\n\nIf this person left, delete this row. If the row stays, the person stays employed.\nReason: "
    )
