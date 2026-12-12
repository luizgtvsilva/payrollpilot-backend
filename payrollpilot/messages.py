"""The text of every finding, built from a template when the API reads it. Messages are never stored."""
from payrollpilot.checks import Finding

ROW_TEXTS = {
    "required_value": "{header} is empty. Every employee needs it.",
    "type_format": "'{value}' in {header} is not a valid {kind}.",
    "duplicate_row": "Employee {employee_id} is in the file more than once.",
    "invalid_national_id": "'{value}' in {header} is not a valid national ID.",
    "invalid_bank_account": "'{value}' in {header} is not a valid bank account.",
    "critical_change": "{header} changed from '{old}' to '{new}'. A second specialist must approve this change.",
    "joiner_id_clash": "New employee {employee_id} has the national ID of employee {existing}. Check the employee ID.",
    "joiner_incomplete": "New employee {employee_id} has no {header}. A new employee needs it.",
    "new_joiner": "New employee {employee_id}. Keep the row to confirm the new employee.",
    "possible_leaver": "Employee {employee_id} is not in the file. Did this person leave?",
    "outside_history": "{header} {value} is outside the usual range of this client, {low} to {high}.",
    "change_above": "{header} changed from {old} to {new}: {change}%, more than {limit}%.",
    "below_minimum": "{header} {value} is below the minimum of {minimum} for {basis}.",
    "same_as_last_cycle": "Every this-cycle amount equals the last approved cycle. Is this the file of the last cycle?",
}
COLUMN_TEXTS = {
    "required_column": "No column is mapped to {field}. Every employee needs it.",
    "unknown_ids": "{count} of {total} employee IDs in {header} are not in the last approved cycle."
                   " Is this the right column, or the right file?",
    "column_range": "The median of {header} is {median}, {ratio} times the usual median of {usual}.",
    "possible_leaver": "{count} of {total} employees of the last approved cycle are not in the file."
                       " Is the file complete?",
}
# Any other folded check; a key of COLUMN_TEXTS would claim a check with a text of its own.
FOLDED_TEXT = "{count} of {total} rows ({share}%) in {header} have this problem: {problem}."
PROBLEMS = {
    "type_format": "values that are not valid",
    "required_value": "empty cells",
    "duplicate_row": "repeated employee IDs",
    "invalid_national_id": "national IDs that are not valid",
    "invalid_bank_account": "bank accounts that are not valid",
    "critical_change": "changes that need a second specialist",
    "joiner_id_clash": "new employees with an existing national ID",
    "joiner_incomplete": "new employees with a missing field",
    "new_joiner": "new employees",
    "outside_history": "values outside the usual range",
    "change_above": "changes above the limit",
    "below_minimum": "amounts below the minimum",
}
HINT_TEXTS = {
    "LOOKS_LIKE_DATE": " The values look like dates.",
    "LOOKS_LIKE_MONEY": " The values look like amounts.",
    "SHIFTED_COLUMN": " The values fit the usual range of {neighbour}. The columns may be shifted.",
    None: " One cause is likely: a wrong mapping, a wrong unit or the wrong file.",
}


def message(finding: Finding, headers: dict[str, str]) -> str:
    fields = finding.values | {
        "header": headers.get(finding.field, finding.field), "field": finding.field,
        "employee_id": finding.employee_id, "problem": PROBLEMS.get(finding.check),
    }
    if finding.level != "column":
        return ROW_TEXTS[finding.check].format(**fields)
    text = COLUMN_TEXTS.get(finding.check, FOLDED_TEXT)
    if finding.check != "required_column":
        text += HINT_TEXTS.get(finding.hint, HINT_TEXTS[None])
    return text.format(**fields)
