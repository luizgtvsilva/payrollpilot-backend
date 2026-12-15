from datetime import date

import pytest

from payrollpilot.db import client_transaction
from payrollpilot.seed import BASELINE_PERIOD, EMPLOYEES_PER_CLIENT, SEEDED_PERIODS, cycle_rows

pytestmark = pytest.mark.usefixtures("fresh_db")


def test_the_seed_approves_june_to_november():
    assert SEEDED_PERIODS == tuple(date(2026, month, 1) for month in range(6, 12))
    assert BASELINE_PERIOD == date(2026, 11, 1)
    with client_transaction("co-andes") as conn:
        counts = dict(conn.execute(
            "select period, count(*) from app.approved_cycle_rows group by period order by period"
        ).fetchall())
    assert counts == {period: len(cycle_rows("co-andes", period)) for period in SEEDED_PERIODS}
    assert counts[BASELINE_PERIOD] == EMPLOYEES_PER_CLIENT


def test_a_month_holds_only_the_employees_who_had_started():
    rows = cycle_rows("co-andes", date(2020, 1, 1))
    assert len(rows) < EMPLOYEES_PER_CLIENT
    assert all(date.fromisoformat(row["start_date"]) < date(2020, 2, 1) for row in rows)


def test_salaries_stay_and_this_cycle_pay_changes_by_month():
    june = {r["employee_id"]: r for r in cycle_rows("co-andes", SEEDED_PERIODS[0])}
    november = {r["employee_id"]: r for r in cycle_rows("co-andes", BASELINE_PERIOD)}
    assert all(november[i]["base_salary"] == row["base_salary"] for i, row in june.items())
    assert {i: r.get("bonus") for i, r in june.items()} != {i: november[i].get("bonus") for i in june}
