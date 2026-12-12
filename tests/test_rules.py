from datetime import date
from decimal import Decimal

import psycopg
import pytest

from payrollpilot.db import app_connect, owner_connect
from payrollpilot.rebuild_db import rebuild_db
from payrollpilot.rules import RuleRejected, active_rules, add_rule, approve_rule

DEC, JAN = date(2026, 12, 1), date(2027, 1, 1)


@pytest.fixture
def rebuilt_after():
    yield
    rebuild_db()  # the tests below add rule rows; later tests must see the seed only


def active(country="CO", period=DEC, client_id="co-andes"):
    with app_connect() as conn:
        return active_rules(conn, country, period, client_id)


def test_seeded_rules_are_active_per_country():
    assert {r.check for r in active()} == {
        "required_field", "national_id", "bank_account", "critical_field", "min_monthly_pay", "outside_history",
        "change_above",
    }
    italian_minimums = [r for r in active("IT", client_id="it-lumen") if r.check == "min_monthly_pay"]
    assert sorted(r.scope["level"] for r in italian_minimums) == ["2", "3", "4", "5"]


@pytest.mark.parametrize("check, params", [
    ("min_monthly_pay", {"amount": -1, "currency": "COP", "full_time_hours": 42}),
    ("min_monthly_pay", {"amount": 1, "currency": "COP", "full_time_hours": 42, "formula": "x"}),
    ("national_id", {"validator": "unknown"}),
    ("no_such_check", {}),
])
def test_rule_with_bad_params_is_refused_on_save(check, params):
    with pytest.raises(RuleRejected), owner_connect() as conn:
        add_rule(conn, country="CO", check=check, params=params, scope=None, effective_from=DEC, created_by="ana")


@pytest.mark.parametrize("check, params, scope", [
    ("change_above", {"field": "weekly_hours", "percent": 10},
     {"collective_agreement": "CCNL Commercio", "level": "4"}),
    ("min_monthly_pay", {"amount": 1, "currency": "COP", "full_time_hours": 42}, {"clientid": "co-andes"}),
    ("min_monthly_pay", {"amount": 1, "currency": "COP", "full_time_hours": 42}, {"collective_agreement": "CCNL"}),
])
def test_rule_with_bad_scope_is_refused_on_save(check, params, scope):
    with pytest.raises(RuleRejected), owner_connect() as conn:
        add_rule(conn, country="CO", check=check, params=params, scope=scope, effective_from=DEC, created_by="ana")


def test_creator_cannot_approve_their_own_rule(rebuilt_after):
    with owner_connect() as conn:
        rule_id = add_rule(conn, country="CO", check="change_above", params={"field": "weekly_hours", "percent": 10},
                           scope=None, effective_from=DEC, created_by="ana")
        with pytest.raises(RuleRejected):
            approve_rule(conn, rule_id, "ana")
    assert not [r for r in active() if r.check == "change_above" and r.params.field == "weekly_hours"]


def test_a_self_approval_row_does_not_activate_a_rule(rebuilt_after):
    # The four-eyes clause in active_rules must hold even if a row got in by another path.
    with owner_connect() as conn:
        rule_id = add_rule(conn, country="CO", check="change_above", params={"field": "weekly_hours", "percent": 10},
                           scope=None, effective_from=DEC, created_by="ana")
        conn.execute("insert into control.rule_approvals (rule_id, approved_by) values (%s, 'ana')", (rule_id,))
    assert not [r for r in active() if r.check == "change_above" and r.params.field == "weekly_hours"]


def test_a_newer_row_wins_from_its_start_date(rebuilt_after):
    with owner_connect() as conn:
        rule_id = add_rule(conn, country="CO", check="min_monthly_pay",
                           params={"amount": 1900000, "currency": "COP", "full_time_hours": 42},
                           scope=None, effective_from=JAN, created_by="ana")
        approve_rule(conn, rule_id, "bruno")
    minimum = lambda period: [r.params.amount for r in active(period=period) if r.check == "min_monthly_pay"]
    assert (minimum(DEC), minimum(JAN)) == ([Decimal("1750000")], [Decimal("1900000")])


def test_a_client_scope_applies_to_that_client_only(rebuilt_after):
    with owner_connect() as conn:
        rule_id = add_rule(conn, country="CO", check="change_above", params={"field": "weekly_hours", "percent": 10},
                           scope={"client_id": "co-andes"}, effective_from=DEC, created_by="ana")
        approve_rule(conn, rule_id, "bruno")
    hours = lambda client_id: [r for r in active(client_id=client_id) if r.check == "change_above"
                               and r.params.field == "weekly_hours"]
    assert (len(hours("co-andes")), len(hours("co-other"))) == (1, 0)


def test_the_app_role_cannot_write_rules():
    with pytest.raises(psycopg.errors.InsufficientPrivilege), app_connect() as conn:
        conn.execute("insert into control.rule_approvals (rule_id, approved_by)"
                     " select rule_id, 'ana' from control.rules limit 1")
