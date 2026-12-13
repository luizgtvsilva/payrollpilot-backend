from dataclasses import asdict
from decimal import Decimal
from datetime import date
from uuid import uuid4

from payrollpilot.checks import groups, in_band, row_findings, run_checks, sound_ids
from payrollpilot.masking import profile_column
from payrollpilot.matching import clean_header
from payrollpilot.rules import PARAMS, Rule
from payrollpilot.seed import SEED_RULES
from payrollpilot.snapshot import baseline_from, compare, read_snapshot

NOV = date(2026, 11, 1)
CO_EMPLOYEE = {
    "employee_id": "EMP0001", "national_id": "1020304050", "base_salary": "2000000", "weekly_hours": "42",
    "bank_code": "1007", "bank_account_type": "AH", "bank_account": "4512345678", "start_date": "2019-03-14",
}


def rules(country):
    return [Rule(uuid4(), c, check, PARAMS[check](**params), scope, date(2026, 1, 1))
            for c, check, params, scope in SEED_RULES if c == country]


def file_of(rows):
    """A file whose headers are the field names of the first row."""
    fields = list(rows[0])
    table = [fields] + [[row.get(f) for f in fields] for row in rows]
    profiles = {clean_header(f): asdict(profile_column([row.get(f) for row in rows])) for f in fields}
    return read_snapshot(table, 0, {clean_header(f): f for f in fields}, profiles)


def findings(rows, stored=(CO_EMPLOYEE,), country="CO"):
    snapshot, baseline = file_of(rows), baseline_from({NOV: list(stored)} if stored else {})
    found = row_findings(snapshot, baseline, compare(snapshot, baseline), rules(country))
    return {(f.employee_id, f.check, f.severity) for f in found}


def test_a_clean_row_has_no_finding():
    assert findings([CO_EMPLOYEE]) == set()


def test_validity_checks_block():
    rows = [
        CO_EMPLOYEE | {"national_id": "", "start_date": "31/02/2020"},
        CO_EMPLOYEE | {"employee_id": "EMP0001"},
    ]
    assert findings(rows) == {
        ("EMP0001", "required_value", "blocking"), ("EMP0001", "type_format", "blocking"),
        ("EMP0001", "duplicate_row", "blocking"),
    }


def test_an_invalid_critical_value_blocks_and_a_valid_change_awaits_approval():
    assert findings([CO_EMPLOYEE | {"bank_account": "12-34"}]) == {("EMP0001", "invalid_bank_account", "blocking")}
    assert findings([CO_EMPLOYEE | {"bank_account": "4598765432"}]) == {
        ("EMP0001", "critical_change", "awaiting_approval"),
    }


def test_each_joiner_gets_one_finding():
    rows = [
        CO_EMPLOYEE,
        CO_EMPLOYEE | {"employee_id": "EMP0099"},                                   # national ID of EMP0001
        CO_EMPLOYEE | {"employee_id": "EMP0098", "national_id": "1122334455", "start_date": ""},
        CO_EMPLOYEE | {"employee_id": "EMP0097", "national_id": "1122334466"},
    ]
    assert findings(rows) == {
        ("EMP0099", "joiner_id_clash", "blocking"), ("EMP0098", "joiner_incomplete", "blocking"),
        ("EMP0097", "new_joiner", "warning"),
    }


def test_a_missing_employee_is_a_possible_leaver():
    other = CO_EMPLOYEE | {"employee_id": "EMP0002", "national_id": "1020304060"}
    assert findings([CO_EMPLOYEE], stored=(CO_EMPLOYEE, other)) == {("EMP0002", "possible_leaver", "warning")}


def test_plausibility_checks_warn_with_direction_and_amount():
    snapshot = file_of([CO_EMPLOYEE | {"base_salary": "1000000"}])
    baseline = baseline_from({NOV: [CO_EMPLOYEE]})
    found = {f.check: f for f in row_findings(snapshot, baseline, compare(snapshot, baseline), rules("CO"))}
    assert set(found) == {"outside_history", "change_above", "below_minimum"}
    assert found["outside_history"].values == {"value": "1,000,000", "low": "1,600,000", "high": "2,400,000"}
    assert (found["change_above"].direction, found["change_above"].amount) == ("down", "1000000")
    assert found["change_above"].values == {"old": "2,000,000", "new": "1,000,000", "change": "50", "limit": "25"}
    assert found["below_minimum"].values == {"value": "1,000,000", "minimum": "1,750,000", "basis": "Colombia"}
    assert found["below_minimum"].rule_id


def test_minimum_pay_uses_the_scope_and_part_time_hours():
    italian = {"employee_id": "M00001", "national_id": "RSSMRA85T10A562S", "base_salary": "1600.00",
               "bank_account": "IT60X0542811101000000123456", "collective_agreement": "CCNL Commercio", "level": "4",
               "weekly_hours": "40", "start_date": "2019-03-14"}
    assert ("M00001", "below_minimum", "warning") in findings([italian], stored=(italian,), country="IT")
    part_time = CO_EMPLOYEE | {"weekly_hours": "21", "base_salary": "900000"}
    assert ("EMP0001", "below_minimum", "warning") not in findings([part_time], stored=(part_time,))  # 875,000


def test_same_as_last_cycle_needs_a_this_cycle_value():
    with_bonus = CO_EMPLOYEE | {"bonus": "100000"}
    assert findings([with_bonus], (with_bonus,)) == {(None, "same_as_last_cycle", "warning")}
    assert findings([CO_EMPLOYEE | {"bonus": ""}], (CO_EMPLOYEE,)) == set()


def test_without_a_baseline_only_validity_and_minimum_run():
    assert findings([CO_EMPLOYEE | {"base_salary": "1000000"}], stored=()) == {
        ("EMP0001", "below_minimum", "warning"),
    }


def test_empty_national_ids_do_not_clash():
    empty = CO_EMPLOYEE | {"national_id": ""}
    found = findings([empty, empty | {"employee_id": "EMP0002"}], stored=(empty,))
    assert ("EMP0002", "new_joiner", "warning") in found
    assert not {c for _, c, _ in found} & {"joiner_id_clash"}


def test_a_client_scoped_minimum_beats_the_unscoped_one():
    unscoped = rules("CO")
    client_rule = Rule(uuid4(), "CO", "min_monthly_pay", PARAMS["min_monthly_pay"](
        amount="2500000", currency="COP", full_time_hours="42"), {"client_id": "co-andes"}, date(2026, 1, 1))
    employee = CO_EMPLOYEE | {"base_salary": "2000000"}
    snapshot, baseline = file_of([employee]), baseline_from({NOV: [employee]})
    found = row_findings(snapshot, baseline, compare(snapshot, baseline), unscoped + [client_rule])
    below = [f for f in found if f.check == "below_minimum"]
    assert [f.values["minimum"] for f in below] == ["2,500,000"]
    assert below[0].values["basis"] == "Colombia"


def run(rows, stored=(CO_EMPLOYEE,), country="CO"):
    snapshot = file_of(rows)
    return run_checks(snapshot, baseline_from({NOV: list(stored)} if stored else {}), rules(country))


def employees(n, **changes):
    return [CO_EMPLOYEE | {"employee_id": f"EMP{i:04d}", "national_id": str(1020304050 + i)} | changes
            for i in range(1, n + 1)]


def test_band():
    assert in_band(Decimal("1"), Decimal("2")) and in_band(Decimal("4"), Decimal("2"))
    assert not in_band(Decimal("4.01"), Decimal("2")) and not in_band(Decimal("1"), Decimal("0"))


def test_a_required_column_that_is_not_mapped_blocks():
    found = run([{k: v for k, v in CO_EMPLOYEE.items() if k != "bank_code"}])
    assert [(f.check, f.level, f.field) for f in found] == [("required_column", "column", "bank_code")]


def test_more_than_20_percent_folds_into_one_column_issue_with_a_hint():
    stored = employees(10)
    five_bad = employees(5, start_date="12/03/2019") + [r | {"start_date": "1800000"} for r in employees(10)[5:]]
    # 5 of 10 rows hold amounts in a date column: 50% > 20%
    found = run(five_bad, stored=stored)
    issue = [f for f in found if f.check == "type_format"]
    assert [(f.level, f.values["count"], f.values["total"], f.hint) for f in issue] == [
        ("column", "5", "10", "LOOKS_LIKE_MONEY"),
    ]
    two_bad = employees(8) + [r | {"start_date": "31/02/2020"} for r in employees(10)[8:]]
    assert [f.level for f in run(two_bad, stored=stored) if f.check == "type_format"] == ["row", "row"]  # 20%


def test_unknown_ids_silence_joiners_and_leavers():
    found = run(employees(10), stored=[r | {"employee_id": f"X{i}"} for i, r in enumerate(employees(10))])
    assert {f.check for f in found} == {"unknown_ids"}


def test_sound_ids_are_good_unique_and_of_this_client():
    stored = employees(5)
    baseline = baseline_from({NOV: stored})

    def sound(*ids):
        snapshot = file_of([r | {"employee_id": i} for r, i in zip(stored, ids)])
        return sound_ids(snapshot, baseline, compare(snapshot, baseline))

    assert sound("EMP0001", "EMP0002", "EMP0003", "EMP0004", "EMP0099")  # a joiner is sound
    assert not sound("EMP0001", "EMP0002", "EMP0003", "EMP0004", "")
    assert not sound("EMP0001", "EMP0002", "EMP0003", "EMP0004", 1.5)
    assert not sound("EMP0001", "EMP0002", "EMP0003", "EMP0004", "EMP0001")
    assert not sound("EMP0001", "EMP0002", "X3", "X4", "X5")  # unknown_ids


def test_a_few_new_joiners_are_not_a_wrong_file():
    stored = employees(3)
    found = run(stored + employees(4)[3:], stored=stored)
    assert {(f.employee_id, f.check, f.level) for f in found} == {("EMP0004", "new_joiner", "row")}


def test_column_range_silences_the_row_plausibility_checks():
    stored = employees(10)
    found = run([r | {"base_salary": "2000"} for r in stored], stored=stored)
    assert [(f.check, f.level, f.values["ratio"]) for f in found] == [("column_range", "column", "0.00")]


def test_missing_employees_fold_over_the_baseline_population():
    stored = employees(10)
    found = run(stored[:7], stored=stored)
    assert [(f.check, f.level, f.values["count"]) for f in found] == [("possible_leaver", "column", "3")]


def test_groups_sort_by_severity_then_amount():
    rows = [CO_EMPLOYEE | {"base_salary": "1000000", "bank_account": "12-34"}]
    ordered = [(g.check, g.severity) for g in groups(run(rows))]
    assert ordered[0] == ("invalid_bank_account", "blocking")
    assert [c for c, _ in ordered[1:]] == ["change_above", "below_minimum", "outside_history"]


def test_a_file_of_one_row_keeps_row_findings():
    found = run([CO_EMPLOYEE | {"bank_account": "12-34"}])
    assert [(f.check, f.level) for f in found] == [("invalid_bank_account", "row")]


def test_two_failures_in_four_rows_stay_row_findings():
    rows = employees(2) + [r | {"start_date": "31/02/2020"} for r in employees(4)[2:]]
    found = run(rows, stored=employees(4))
    assert [f.level for f in found if f.check == "type_format"] == ["row", "row"]
