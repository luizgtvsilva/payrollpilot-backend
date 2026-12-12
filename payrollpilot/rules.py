"""Rule rows (design 7.2): parameters per country that turn checks on. The check library holds the logic."""
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from payrollpilot.fields import FIELDS
from payrollpilot.validators import VALIDATORS

Field_ = Literal[FIELDS]  # type: ignore[valid-type]  # built from the field list, never retyped
ValidatorName = Literal[tuple(VALIDATORS)]  # type: ignore[valid-type]


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RequiredField(_Params):
    field: Field_
    applies_to: Literal["all", "joiners"]


class Validator(_Params):
    validator: ValidatorName


class CriticalField(_Params):
    field: Field_


class MinMonthlyPay(_Params):
    amount: Decimal = Field(gt=0)
    currency: Literal["COP", "EUR"]
    full_time_hours: Decimal = Field(gt=0)


class OutsideHistory(_Params):
    field: Field_
    widen: Decimal = Field(ge=0, le=1)


class ChangeAbove(_Params):
    field: Field_
    percent: Decimal = Field(gt=0)


PARAMS: dict[str, type[BaseModel]] = {
    "required_field": RequiredField,
    "national_id": Validator,
    "bank_account": Validator,
    "critical_field": CriticalField,
    "min_monthly_pay": MinMonthlyPay,
    "outside_history": OutsideHistory,
    "change_above": ChangeAbove,
}
# Checks that hold one rule per field: a newer row for the same field replaces the older one.
KEYED_BY_FIELD = {"required_field", "critical_field", "outside_history", "change_above"}


@dataclass(frozen=True)
class Rule:
    rule_id: UUID
    country: str
    check: str
    params: BaseModel
    scope: dict | None
    effective_from: date


class RuleRejected(Exception):
    pass


def add_rule(
    conn: psycopg.Connection, *, country: str, check: str, params: dict, scope: dict | None, effective_from: date,
    created_by: str, effective_to: date | None = None,
) -> UUID:
    if check not in PARAMS:
        raise RuleRejected(f"unknown check {check}")
    try:
        valid = PARAMS[check](**params)
    except ValidationError as error:
        # Error types only: the messages quote the values.
        raise RuleRejected(f"bad parameters for {check}: {', '.join(e['type'] for e in error.errors())}") from None
    valid_scopes = [{"client_id"}] + ([{"collective_agreement", "level"}] if check == "min_monthly_pay" else [])
    if scope is not None and (set(scope) not in valid_scopes or not all(isinstance(v, str) for v in scope.values())):
        raise RuleRejected(f"bad scope for {check}")
    rule_id = uuid4()
    conn.execute(
        "insert into control.rules (rule_id, country, check_name, params, scope, effective_from, effective_to,"
        " created_by) values (%s, %s, %s, %s, %s, %s, %s, %s)",
        (rule_id, country, check, Jsonb(valid.model_dump(mode="json")), None if scope is None else Jsonb(scope),
         effective_from, effective_to, created_by),
    )
    return rule_id


def approve_rule(conn: psycopg.Connection, rule_id: UUID, user: str) -> None:
    created_by = conn.execute("select created_by from control.rules where rule_id = %s", (rule_id,)).fetchone()
    if created_by is None or created_by[0] == user:
        raise RuleRejected("a rule needs approval from a user other than its creator")
    conn.execute("insert into control.rule_approvals (rule_id, approved_by) values (%s, %s)", (rule_id, user))


def active_rules(conn: psycopg.Connection, country: str, period: date, client_id: str) -> list[Rule]:
    rows = conn.execute(
        "select rule_id, check_name, params, scope, effective_from from control.rules r"
        " where country = %s and effective_from <= %s and (effective_to is null or effective_to > %s)"
        " and exists (select 1 from control.rule_approvals a"
        "             where a.rule_id = r.rule_id and a.approved_by <> r.created_by)"
        " and (scope is null or scope->>'client_id' = %s"
        "      or (check_name = 'min_monthly_pay' and scope->>'collective_agreement' is not null))"
        " order by effective_from",
        (country, period, period, client_id),
    ).fetchall()
    latest: dict[tuple, Rule] = {}  # ordered by effective_from, so a later row overwrites an earlier one
    for rule_id, check, params, scope, effective_from in rows:
        if check in KEYED_BY_FIELD:
            key = (check, params["field"])
        elif check == "min_monthly_pay":
            key = (check, json.dumps(scope, sort_keys=True))
        else:
            key = (check,)  # one row per check
        latest[key] = Rule(rule_id, country, check, PARAMS[check](**params), scope, effective_from)
    return list(latest.values())
