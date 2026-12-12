import re
from collections.abc import Callable

# Values of the characters at odd positions (1st, 3rd, ...) of a Codice fiscale.
ODD = dict(zip(
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    [1, 0, 5, 7, 9, 13, 15, 17, 19, 21,
     1, 0, 5, 7, 9, 13, 15, 17, 19, 21, 2, 4, 18, 20, 11, 3, 6, 8, 12, 14, 16, 10, 22, 25, 24, 23],
))


def codice_fiscale_check_char(first15: str) -> str:
    """The 16th character of an Italian Codice fiscale, computed from the first 15."""
    total = sum(
        ODD[c] if i % 2 == 0 else (int(c) if c.isdigit() else ord(c) - ord("A"))
        for i, c in enumerate(first15)
    )
    return chr(ord("A") + total % 26)


def iban_check_digits(country: str, bban: str) -> str:
    """The two IBAN check digits (ISO 7064, mod 97) for a country and its BBAN."""
    n = int("".join(str(int(c, 36)) for c in bban + country + "00"))
    return f"{98 - n % 97:02d}"


def _clean(value: str) -> str:
    return value.strip().replace(" ", "").upper()


def is_iban(value: str) -> bool:
    value = _clean(value)
    if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]+", value):
        return False
    if len(value) != 27 if value.startswith("IT") else not 15 <= len(value) <= 34:
        return False
    return iban_check_digits(value[:2], value[4:]) == value[2:4]


def is_codice_fiscale(value: str) -> bool:
    value = _clean(value)
    return bool(re.fullmatch(r"[A-Z]{6}[0-9]{2}[ABCDEHLMPRST][0-9]{2}[A-Z][0-9]{3}[A-Z]", value)) \
        and codice_fiscale_check_char(value[:15]) == value[15]


def is_co_cedula(value: str) -> bool:
    return bool(re.fullmatch(r"[1-9][0-9]{5,9}", _clean(value)))


def is_co_bank_account(value: str) -> bool:
    return bool(re.fullmatch(r"[0-9]{6,20}", _clean(value)))


VALIDATORS: dict[str, Callable[[str], bool]] = {
    "iban": is_iban, "codice_fiscale": is_codice_fiscale, "co_cedula": is_co_cedula,
    "co_bank_account": is_co_bank_account,
}
