"""The text of every finding, built from a template when the API reads it. Messages are never stored."""
from decimal import Decimal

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


# Not the locale: the month must read the same on every server.
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
SUGGESTION_TEXTS = {
    "scaled_power_of_10": "Same as {month}: the value was {times} times too {size}.",
    "moved_column": "Same as {month}: the value belonged in {header}.",
    "digits_swapped": "Same as {month}: two digits were swapped.",
    "day_month_swapped": "Same as {month}: the day and the month were swapped.",
    "other": "Same as {month}: the value was corrected by hand.",
}


def suggestion_text(suggestion: dict[str, str], headers: dict[str, str]) -> str:
    year, month = suggestion["period"].split("-")[:2]
    detail = suggestion.get("detail")
    fields = {"month": f"{MONTHS[int(month) - 1]} {year}", "header": headers.get(detail, detail)}
    if suggestion["kind"] == "scaled_power_of_10":
        factor = Decimal(detail)
        fields |= {"times": int(1 / factor if factor < 1 else factor), "size": "large" if factor < 1 else "small"}
    text = SUGGESTION_TEXTS[suggestion["kind"]].format(**fields)
    return text + (f" Suggested value: {suggestion['value']}." if "value" in suggestion else "")


CELL_END = "To fix it, edit the cell. To keep the value, leave it and write why after 'Reason:'."
COLUMN_END = "Fix the column in the file, or re-map the column in PayrollPilot."
LEAVER_END = "If this person left, delete this row. If the row stays, the person stays employed."


def finding_text(finding: Finding, headers: dict[str, str]) -> str:
    text = message(finding, headers)
    return text + f"\n{suggestion_text(finding.suggestion, headers)}" if finding.suggestion else text


def cell_note(lines: list[str], reason: str | None) -> str:
    return "\n\n".join(lines) + f"\n\n{CELL_END}\nReason: {reason or ''}"


def column_note(lines: list[str]) -> str:
    return "\n\n".join(lines) + f"\n\n{COLUMN_END}"


def leaver_note(line: str) -> str:
    return f"{line}\n\n{LEAVER_END}\nReason: "
