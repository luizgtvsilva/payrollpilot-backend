import re
from datetime import date
from decimal import Decimal

import pytest

from payrollpilot.synthetic import make_employees, make_pay
from payrollpilot.validators import codice_fiscale_check_char, iban_check_digits

CODICE_FISCALE = re.compile(r"[A-Z]{6}\d{2}[ABCDEHLMPRST]\d{2}[A-Z]\d{3}[A-Z]")


def test_codice_fiscale_check_char_matches_known_codes():
    assert codice_fiscale_check_char("RSSMRA85T10A562") == "S"
    assert codice_fiscale_check_char("MRTMTT91D08F205") == "J"


def test_iban_check_digits_match_known_ibans():
    assert iban_check_digits("IT", "X0542811101000000123456") == "60"
    assert iban_check_digits("DE", "370400440532013000") == "89"


def test_employees_are_deterministic():
    assert make_employees("IT", 5, seed=1) == make_employees("IT", 5, seed=1)
    assert make_employees("IT", 5, seed=1) != make_employees("IT", 5, seed=2)


def test_italian_employees_have_valid_codes():
    for row in make_employees("IT", 50, seed=1):
        cf = row["national_id"]
        assert CODICE_FISCALE.fullmatch(cf)
        assert codice_fiscale_check_char(cf[:15]) == cf[15]
        iban = row["bank_account"]
        assert len(iban) == 27 and iban.startswith("IT")
        assert iban_check_digits("IT", iban[4:]) == iban[2:4]
        assert Decimal(row["base_salary"]).as_tuple().exponent == -2
        assert row["collective_agreement"] == "CCNL Commercio"


def test_colombian_employees_have_cedulas_and_whole_peso_salaries():
    for row in make_employees("CO", 50, seed=1):
        assert re.fullmatch(r"[1-9]\d{7,9}", row["national_id"])
        assert row["base_salary"].isdigit() and int(row["base_salary"]) >= 1_751_000
        assert row["bank_account_type"] in {"AH", "CC"}
        assert re.fullmatch(r"\d{10,11}", row["bank_account"])


@pytest.mark.parametrize("country", ["CO", "IT"])
def test_employee_ids_and_national_ids_are_unique(country):
    rows = make_employees(country, 200, seed=7)
    assert len({r["employee_id"] for r in rows}) == 200
    assert len({r["national_id"] for r in rows}) == 200


def test_pay_differs_by_period_and_repeats_for_the_same_period():
    ids = [f"EMP{n:04d}" for n in range(1, 21)]
    assert make_pay("CO", ids, date(2026, 12, 1)) == make_pay("CO", ids, date(2026, 12, 1))
    assert make_pay("CO", ids, date(2026, 12, 1)) != make_pay("CO", ids, date(2027, 1, 1))
    amounts = [v for pay in make_pay("IT", ids, date(2026, 12, 1)).values() for v in pay.values()]
    assert amounts and all(Decimal(a).as_tuple().exponent == -2 for a in amounts)
