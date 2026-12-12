# tests/test_validators.py
import pytest

from payrollpilot.validators import VALIDATORS


@pytest.mark.parametrize("name, value, valid", [
    ("iban", "IT60X0542811101000000123456", True),
    ("iban", "IT60 X054 2811 1010 0000 0123 456", True),
    ("iban", "IT00X0542811101000000123456", False),
    ("iban", "IT60X054281110100000012345", False),  # 26 characters
    ("codice_fiscale", "RSSMRA85T10A562S", True),
    ("codice_fiscale", "RSSMRA85T10A562T", False),
    ("codice_fiscale", "RSSMRA85T10A56", False),
    ("co_cedula", "1020304050", True),
    ("co_cedula", "0102030405", False),
    ("co_cedula", "12AB", False),
    ("co_bank_account", "4512345678", True),
    ("co_bank_account", "12-34", False),
])
def test_validators(name, value, valid):
    assert VALIDATORS[name](value) is valid


@pytest.mark.parametrize("name, value", [
    ("codice_fiscale", "RSSMRA٨٥T10A562S"),
    ("co_cedula", "102030405٠"),
    ("co_bank_account", "45123456٧٨"),
])
def test_non_ascii_digits_are_invalid_not_an_error(name, value):
    assert VALIDATORS[name](value) is False
