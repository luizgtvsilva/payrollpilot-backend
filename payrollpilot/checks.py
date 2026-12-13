"""The check library (design 7.2): pure functions of the snapshot, the baseline, the comparison and the rules.
A check never changes a value."""
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from decimal import Decimal
from statistics import median as _median

from payrollpilot.fields import FIELD_TYPES, REQUIRED, STANDING_NUMERIC, THIS_CYCLE
from payrollpilot.rules import Rule
from payrollpilot.snapshot import Baseline, Comparison, FileRow, Snapshot, compare
from payrollpilot.validators import VALIDATORS
from payrollpilot.values import Parsed, amount_text, parse

SEVERITY = {
    "required_column": "blocking", "unknown_ids": "blocking", "required_value": "blocking",
    "type_format": "blocking", "duplicate_row": "blocking", "invalid_bank_account": "blocking",
    "invalid_national_id": "blocking", "joiner_id_clash": "blocking", "joiner_incomplete": "blocking",
    "critical_change": "awaiting_approval",
    "column_range": "warning", "new_joiner": "warning", "possible_leaver": "warning", "outside_history": "warning",
    "change_above": "warning", "below_minimum": "warning", "same_as_last_cycle": "warning",
}
KINDS = {"money": "amount", "hours": "number", "date": "date", "id": "identifier"}
COUNTRY_NAMES = {"CO": "Colombia", "IT": "Italy"}
COLUMN_ISSUE_SHARE = Decimal("0.20")  # a column issue needs strictly more than this share (R12)
# In a file of 1-4 employees one failure is above 20%. A "wrong mapping, wrong unit or wrong file" column issue would
# be false there and would drop the cell position that the highlighted copy needs.
MIN_COLUMN_ISSUE_ROWS = 3
RANGE_BAND = (Decimal("0.5"), Decimal("2"))
SEVERITY_ORDER = {"blocking": 0, "awaiting_approval": 1, "warning": 2}
JOINER_AND_LEAVER = ("joiner_id_clash", "joiner_incomplete", "new_joiner", "possible_leaver")
PLAUSIBILITY = ("outside_history", "change_above", "below_minimum")


@dataclass(frozen=True)
class Finding:
    check: str
    severity: str
    level: str  # "row", "column" or "file"
    field: str | None = None
    row: int | None = None  # the file row index, for the highlighted copy
    employee_id: str | None = None
    values: dict[str, str] = dataclass_field(default_factory=dict)  # what the message shows, already formatted
    direction: str | None = None  # "up" or "down"
    amount: str | None = None  # the amount at stake, for sorting
    hint: str | None = None
    rule_id: str | None = None  # the rule version used (design 7.2)
    suggestion: dict[str, str] | None = None  # a past fix of the same field and check; never changes a value
    id: str | None = None  # set when stored


def _finding(check: str, file_row: FileRow | None, rule: Rule | None = None, **kwargs) -> Finding:
    key = file_row.values.get("employee_id") if file_row else None
    return Finding(
        check, SEVERITY[check], "row", row=file_row.row if file_row else None,
        employee_id=key.value if key and key.ok else None, rule_id=str(rule.rule_id) if rule else None, **kwargs,
    )


def _rules(rules: list[Rule], check: str) -> list[Rule]:
    return [rule for rule in rules if rule.check == check]


def _number(parsed: Parsed | None) -> Decimal | None:
    return parsed.value if parsed and parsed.ok and isinstance(parsed.value, Decimal) else None


def _text(parsed: Parsed | None) -> str | None:
    return str(parsed.value) if parsed and parsed.ok and parsed.value is not None else None


def _required_value(snapshot: Snapshot, rules: list[Rule]) -> list[Finding]:
    required = {REQUIRED[0]: None}
    required |= {r.params.field: r for r in _rules(rules, "required_field") if r.params.applies_to == "all"}
    return [
        _finding("required_value", file_row, rule, field=name)
        for file_row in snapshot.rows for name, rule in required.items()
        if name in file_row.values and file_row.values[name].ok and file_row.values[name].value is None
    ]


def _type_format(snapshot: Snapshot) -> list[Finding]:
    return [
        _finding("type_format", file_row, field=name,
                 values={"value": parsed.text, "kind": KINDS[FIELD_TYPES[name]]})
        for file_row in snapshot.rows for name, parsed in file_row.values.items() if not parsed.ok
    ]


def _duplicate_row(comparison: Comparison) -> list[Finding]:
    return [_finding("duplicate_row", file_row, field="employee_id") for file_row in comparison.duplicates]


def _invalid_values(snapshot: Snapshot, rules: list[Rule]) -> list[Finding]:
    found = []
    for check, name in (("bank_account", "invalid_bank_account"), ("national_id", "invalid_national_id")):
        for rule in _rules(rules, check):
            for file_row in snapshot.rows:
                value = _text(file_row.values.get(check))
                if value and not VALIDATORS[rule.params.validator](value):
                    found.append(_finding(name, file_row, rule, field=check, values={"value": value}))
    return found


def _critical_change(comparison: Comparison, rules: list[Rule]) -> list[Finding]:
    # The validator rows are keyed by the field they check (national_id, bank_account).
    validators = {r.check: VALIDATORS[r.params.validator] for r in rules if r.check in ("national_id", "bank_account")}
    found = []
    for rule in _rules(rules, "critical_field"):
        for change in comparison.changes:
            valid = change.field not in validators or validators[change.field](str(change.new.value))
            if change.field == rule.params.field and valid:
                found.append(Finding(
                    "critical_change", SEVERITY["critical_change"], "row", field=change.field, row=change.row,
                    employee_id=change.employee_id, rule_id=str(rule.rule_id),
                    values={"old": change.old.text, "new": change.new.text},
                ))
    return found


def _joiners(snapshot: Snapshot, baseline: Baseline, comparison: Comparison, rules: list[Rule]) -> list[Finding]:
    owners = {_text(p.get("national_id")): i for i, p in baseline.employees.items() if _text(p.get("national_id"))}
    required = [r for r in _rules(rules, "required_field") if r.params.applies_to == "joiners"]
    found = []
    for file_row in comparison.joiners.values():
        national_id = _text(file_row.values.get("national_id"))
        existing = owners.get(national_id) if national_id else None
        missing = [r for r in required if _text(file_row.values.get(r.params.field)) is None
                   and file_row.values.get(r.params.field, Parsed(None, True, "")).ok]
        if existing:  # one cause, one finding (R16): the clash first, then the missing fields
            found.append(_finding("joiner_id_clash", file_row, field="national_id", values={"existing": existing}))
        elif missing:
            found += [_finding("joiner_incomplete", file_row, r, field=r.params.field) for r in missing]
        else:
            found.append(_finding("new_joiner", file_row))
    return found


def clashing_ids(baseline: Baseline, comparison: Comparison) -> set[str]:
    """The approved employees whose national ID a joiner has: the joiner is probably their row with a mistyped ID."""
    of_joiners = {_text(r.values.get("national_id")) for r in comparison.joiners.values()} - {None}
    return {i for i, values in baseline.employees.items() if _text(values.get("national_id")) in of_joiners}


def _possible_leavers(comparison: Comparison) -> list[Finding]:
    return [
        Finding("possible_leaver", SEVERITY["possible_leaver"], "row", employee_id=employee_id)
        for employee_id in comparison.possible_leavers
    ]


def _outside_history(snapshot: Snapshot, baseline: Baseline, rules: list[Rule]) -> list[Finding]:
    found = []
    for rule in _rules(rules, "outside_history"):
        history = baseline.history.get(rule.params.field)
        if not history:
            continue
        low, high = min(history) * (1 - rule.params.widen), max(history) * (1 + rule.params.widen)
        for file_row in snapshot.rows:
            value = _number(file_row.values.get(rule.params.field))
            if value is not None and not low <= value <= high:
                found.append(_finding(
                    "outside_history", file_row, rule, field=rule.params.field,
                    values={"value": amount_text(value), "low": amount_text(low), "high": amount_text(high)},
                    direction="up" if value > high else "down",
                    amount=format(value - high if value > high else low - value, "f"),
                ))
    return found


def _change_above(comparison: Comparison, rules: list[Rule]) -> list[Finding]:
    found = []
    for rule in _rules(rules, "change_above"):
        for change in comparison.changes:
            old, new = _number(change.old), _number(change.new)
            if change.field != rule.params.field or old is None or new is None or old <= 0:
                continue
            percent = abs(new - old) / old * 100
            if percent > rule.params.percent:
                found.append(Finding(
                    "change_above", SEVERITY["change_above"], "row", field=change.field, row=change.row,
                    employee_id=change.employee_id, rule_id=str(rule.rule_id),
                    values={"old": amount_text(old), "new": amount_text(new), "change": f"{percent:.0f}",
                            "limit": f"{rule.params.percent:.0f}"},
                    direction="up" if new > old else "down", amount=format(abs(new - old), "f"),
                ))
    return found


def _minimum_rule(rules: list[Rule], file_row: FileRow) -> Rule | None:
    """The rule of the row's collective agreement and level, else the client's rule, else the rule with no scope."""
    agreement, level = (_text(file_row.values.get(f)) for f in ("collective_agreement", "level"))
    fallback = {}
    for rule in _rules(rules, "min_monthly_pay"):
        if "collective_agreement" not in (rule.scope or {}):
            fallback[rule.scope is None] = rule  # False: the client's rule
        elif agreement and level and (rule.scope["collective_agreement"].lower(), rule.scope["level"].lower()) == (
            agreement.lower(), level.lower()
        ):
            return rule
    return fallback.get(False) or fallback.get(True)


def _below_minimum(snapshot: Snapshot, rules: list[Rule]) -> list[Finding]:
    found = []
    for file_row in snapshot.rows:
        value, rule = _number(file_row.values.get("base_salary")), _minimum_rule(rules, file_row)
        if value is None or rule is None:
            continue
        minimum, hours = rule.params.amount, _number(file_row.values.get("weekly_hours"))
        basis = COUNTRY_NAMES[rule.country] if "collective_agreement" not in (rule.scope or {}) else (
            f"{rule.scope['collective_agreement']} level {rule.scope['level']}"
        )
        if hours is not None and hours < rule.params.full_time_hours:  # part time (R10)
            minimum = minimum * hours / rule.params.full_time_hours
            basis += f", {amount_text(hours)} of {amount_text(rule.params.full_time_hours)} hours"
        if value < minimum:
            found.append(_finding(
                "below_minimum", file_row, rule, field="base_salary", amount=format(minimum - value, "f"),
                values={"value": amount_text(value), "minimum": amount_text(minimum), "basis": basis},
            ))
    return found


def _same_as_last_cycle(snapshot: Snapshot, baseline: Baseline, comparison: Comparison) -> list[Finding]:
    fields = THIS_CYCLE & snapshot.columns.keys()
    if not comparison.known or not any(
        row.values[name].value is not None for row in snapshot.rows for name in fields
    ):
        return []
    same = all(
        row.values[name].ok and row.values[name].value == baseline.employees[employee_id][name].value
        for employee_id, row in comparison.known.items() for name in fields
    )
    if not same:
        return []
    return [Finding("same_as_last_cycle", SEVERITY["same_as_last_cycle"], "file", hint="SAME_AS_LAST_CYCLE")]


def row_findings(snapshot: Snapshot, baseline: Baseline, comparison: Comparison, rules: list[Rule]) -> list[Finding]:
    return [
        *_required_value(snapshot, rules), *_type_format(snapshot), *_duplicate_row(comparison),
        *_invalid_values(snapshot, rules), *_critical_change(comparison, rules),
        *_joiners(snapshot, baseline, comparison, rules), *_possible_leavers(comparison),
        *_outside_history(snapshot, baseline, rules), *_change_above(comparison, rules),
        *_below_minimum(snapshot, rules), *_same_as_last_cycle(snapshot, baseline, comparison),
    ]


def median(values: list[Decimal]) -> Decimal | None:
    return _median(values) if values else None


def in_band(value: Decimal, reference: Decimal) -> bool:
    return reference > 0 and RANGE_BAND[0] <= value / reference <= RANGE_BAND[1]


def _column_finding(check: str, field: str | None, **kwargs) -> Finding:
    return Finding(check, SEVERITY[check], "column", field=field, **kwargs)


def _required_column(snapshot: Snapshot, rules: list[Rule]) -> list[Finding]:
    return [
        _column_finding("required_column", r.params.field, rule_id=str(r.rule_id))
        for r in _rules(rules, "required_field")
        if r.params.applies_to == "all" and r.params.field not in snapshot.columns
    ]


def _unknown_ids(comparison: Comparison, baseline: Baseline) -> list[Finding]:
    total = len(comparison.known) + len(comparison.joiners)
    count = len(comparison.joiners)
    if baseline.period is None or count < MIN_COLUMN_ISSUE_ROWS or count <= COLUMN_ISSUE_SHARE * total:
        return []
    values = {"count": str(count), "total": str(total), "share": f"{Decimal(count) / total * 100:.0f}"}
    return [_column_finding("unknown_ids", "employee_id", values=values)]


def sound_ids(snapshot: Snapshot, baseline: Baseline, comparison: Comparison) -> bool:
    """Every row has a good employee ID of its own, and the IDs are those of this client."""
    own = len(comparison.known) + len(comparison.joiners)  # rows with an empty, bad or repeated ID are in neither
    return own == len(snapshot.rows) and not _unknown_ids(comparison, baseline)


def _column_range(snapshot: Snapshot, baseline: Baseline) -> list[Finding]:
    found = []
    for field in sorted(STANDING_NUMERIC & snapshot.columns.keys()):
        usual = median(baseline.history.get(field, []))
        column = median([n for r in snapshot.rows if (n := _number(r.values.get(field))) is not None])
        if usual is None or column is None or in_band(column, usual) or usual <= 0:  # no ratio against zero
            continue
        # A column shifted by one place holds the values of its neighbour.
        neighbours = [f for f, i in snapshot.columns.items() if abs(i - snapshot.columns[field]) == 1]
        neighbour = next((f for f in sorted(neighbours) if baseline.history.get(f)
                          and in_band(column, median(baseline.history[f]))), None)
        found.append(_column_finding(
            "column_range", field, hint="SHIFTED_COLUMN" if neighbour else None,
            values={"median": amount_text(column), "usual": amount_text(usual), "ratio": f"{column / usual:.2f}"}
            | ({"neighbour": neighbour} if neighbour else {}),
        ))
    return found


def _type_hint(failing: list[Finding], field: str) -> str | None:
    """Failing cells that parse as another type point to a wrong mapping."""
    def share(kind: str) -> bool:
        parsed = [parse(kind, f.values["value"], None).ok for f in failing]
        return sum(parsed) * 2 > len(parsed)
    if share("date"):
        return "LOOKS_LIKE_DATE"
    return "LOOKS_LIKE_MONEY" if FIELD_TYPES[field] != "money" and share("money") else None


def _fold(findings: list[Finding], file_rows: int, baseline_employees: int) -> list[Finding]:
    """A row check that fails on more than COLUMN_ISSUE_SHARE of its population has one cause (R12)."""
    by_key: dict[tuple[str, str | None], list[Finding]] = {}
    for finding in findings:
        by_key.setdefault((finding.check, finding.field), []).append(finding)
    result = []
    for (check, field), same in by_key.items():
        total = baseline_employees if check == "possible_leaver" else file_rows
        if same[0].level != "row" or len(same) < MIN_COLUMN_ISSUE_ROWS or len(same) <= COLUMN_ISSUE_SHARE * total:
            result += same
            continue
        values = {"count": str(len(same)), "total": str(total), "share": f"{Decimal(len(same)) / total * 100:.0f}"}
        hint = _type_hint(same, field) if check == "type_format" else None
        # The issue keeps the amount at stake and a common direction, so it sorts with the rows it replaces.
        amounts = [Decimal(f.amount) for f in same if f.amount]
        directions = {f.direction for f in same}
        result.append(_column_finding(
            check, field, values=values, hint=hint, amount=format(sum(amounts), "f") if amounts else None,
            direction=directions.pop() if len(directions) == 1 else None,
        ))
    return result


def run_checks(snapshot: Snapshot, baseline: Baseline, rules: list[Rule]) -> list[Finding]:
    comparison = compare(snapshot, baseline)
    unknown = _unknown_ids(comparison, baseline)
    ranges = _column_range(snapshot, baseline)
    silenced = {("column_range", f.field) for f in ranges}
    rows = [
        f for f in row_findings(snapshot, baseline, comparison, rules)
        if not (unknown and f.check in JOINER_AND_LEAVER)
        and not (f.check in PLAUSIBILITY and ("column_range", f.field) in silenced)
    ]
    folded = _fold(rows, len(snapshot.rows), len(baseline.employees))
    return [*_required_column(snapshot, rules), *unknown, *folded, *ranges]


@dataclass(frozen=True)
class FindingGroup:
    check: str
    field: str | None
    severity: str
    direction: str | None
    amount: Decimal  # the sum of the amounts, for sorting
    findings: list[Finding]


def groups(findings: list[Finding]) -> list[FindingGroup]:
    by_key: dict[tuple[str, str | None, str | None], list[Finding]] = {}
    for finding in findings:
        by_key.setdefault((finding.check, finding.field, finding.direction), []).append(finding)
    found = [
        FindingGroup(check, field, SEVERITY[check], direction, sum((Decimal(f.amount or 0) for f in same), Decimal(0)),
                     same)
        for (check, field, direction), same in by_key.items()
    ]
    return sorted(found, key=lambda g: (SEVERITY_ORDER[g.severity], -g.amount, g.check))
