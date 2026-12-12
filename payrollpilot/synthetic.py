"""Deterministic synthetic employees. Synthetic data only; the amounts are not verified against official sources."""

import random
import string
from datetime import date, timedelta

from payrollpilot.validators import codice_fiscale_check_char, iban_check_digits

NAMES = {
    "CO": (
        ["Andrés", "Camila", "Juan", "Laura", "Santiago", "Valentina", "Carlos", "Daniela"],
        ["García", "Rodríguez", "Martínez", "López", "Gómez", "Hernández", "Díaz", "Moreno"],
    ),
    "IT": (
        ["Marco", "Giulia", "Luca", "Francesca", "Alessandro", "Chiara", "Matteo", "Sara"],
        ["Rossi", "Russo", "Ferrari", "Esposito", "Bianchi", "Romano", "Colombo", "Ricci"],
    ),
}
CO_BANK_CODES = ["1001", "1007", "1013", "1023", "1051"]
CF_MONTHS = "ABCDEHLMPRST"
FIRST_START = date(2015, 1, 1)
LAST_START = date(2026, 10, 31)


def make_employees(country: str, count: int, seed: int) -> list[dict[str, str]]:
    """`count` employees for `country` ("CO" or "IT"). The same arguments give the same list."""
    rng = random.Random(seed)
    country_fields = {"CO": _colombian_fields, "IT": _italian_fields}[country]
    first_names, last_names = NAMES[country]
    rows, seen = [], set()
    for n in range(1, count + 1):
        fields = country_fields(rng)
        while fields["national_id"] in seen:
            fields = country_fields(rng)
        seen.add(fields["national_id"])
        rows.append({
            "employee_id": f"EMP{n:04d}" if country == "CO" else f"M{n:05d}",
            "first_name": rng.choice(first_names),
            "last_name": rng.choice(last_names),
            "start_date": (FIRST_START + timedelta(days=rng.randrange((LAST_START - FIRST_START).days + 1))).isoformat(),
            **fields,
        })
    return rows


def _digits(rng: random.Random, k: int) -> str:
    return "".join(rng.choices(string.digits, k=k))


def _colombian_fields(rng: random.Random) -> dict[str, str]:
    return {
        "national_id": str(rng.randrange(10_000_000, 10_000_000_000)),  # cédula: 8–10 digits, no leading 0
        "base_salary": str(rng.randrange(1_751, 9_001) * 1_000),  # whole pesos
        "weekly_hours": "42",
        "bank_code": rng.choice(CO_BANK_CODES),
        "bank_account_type": rng.choice(["AH", "CC"]),
        "bank_account": _digits(rng, rng.choice([10, 11])),
    }


def _italian_fields(rng: random.Random) -> dict[str, str]:
    # ponytail: Codice fiscale characters are random, not derived from the name and birth date.
    first15 = (
        "".join(rng.choices(string.ascii_uppercase, k=6)) + _digits(rng, 2) + rng.choice(CF_MONTHS)
        + f"{rng.randrange(1, 32):02d}" + rng.choice(string.ascii_uppercase) + _digits(rng, 3)
    )
    # ponytail: random CIN letter; the IBAN check is mod 97 only. Compute the CIN if a check ever needs it.
    bban = rng.choice(string.ascii_uppercase) + _digits(rng, 5) + _digits(rng, 5) + _digits(rng, 12)
    cents = rng.randrange(190_000, 420_001)
    return {
        "national_id": first15 + codice_fiscale_check_char(first15),
        "base_salary": f"{cents // 100}.{cents % 100:02d}",
        "weekly_hours": "40",
        "bank_account": "IT" + iban_check_digits("IT", bban) + bban,
        "collective_agreement": "CCNL Commercio",
        "level": rng.choice(["2", "3", "4", "5"]),
    }


def make_pay(country: str, employee_ids: list[str], period: date) -> dict[str, dict[str, str]]:
    """This-cycle bonus and overtime for about a quarter of the employees each. The amounts differ by period."""
    rng = random.Random(f"{country}:{period.isoformat()}")
    pay: dict[str, dict[str, str]] = {}
    for employee_id in employee_ids:
        for field in ("bonus", "overtime"):
            if rng.random() < 0.25:
                if country == "CO":
                    amount = str(rng.randrange(50, 601) * 1000)
                else:
                    cents = rng.randrange(5000, 60001)
                    amount = f"{cents // 100}.{cents % 100:02d}"
                pay.setdefault(employee_id, {})[field] = amount
    return pay
