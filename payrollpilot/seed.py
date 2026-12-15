from datetime import date

from payrollpilot.crypto import client_cipher, new_wrapped_data_key, seal_json
from payrollpilot.db import client_transaction, owner_connect
from payrollpilot.rules import add_rule, approve_rule
from payrollpilot.synthetic import make_employees, make_pay

CLIENTS = [("co-andes", "Andes Alimentos S.A.S.", "CO"), ("it-lumen", "Lumen Design S.r.l.", "IT")]
USERS = ["ana", "bruno"]
USER_CLIENTS = [("ana", "co-andes"), ("ana", "it-lumen"), ("bruno", "co-andes")]
SEEDED_PERIODS = tuple(date(2026, month, 1) for month in range(6, 12))
BASELINE_PERIOD = SEEDED_PERIODS[-1]
EMPLOYEES_PER_CLIENT = 20
# Generic headers per country, in cleaned form (decision 40). The salary headers are left out on purpose, so the model
# runs in demo cycle 1.
HEADER_DICTIONARY = {
    "CO": {
        "codigo empleado": "employee_id", "nombres": "first_name", "apellidos": "last_name", "cedula": "national_id",
        "fecha de ingreso": "start_date", "horas semanales": "weekly_hours", "banco": "bank_code",
        "tipo de cuenta": "bank_account_type", "numero de cuenta": "bank_account", "bonificacion": "bonus",
        "valor horas extra": "overtime",
    },
    "IT": {
        "matricola": "employee_id", "nome": "first_name", "cognome": "last_name", "codice fiscale": "national_id",
        "data assunzione": "start_date", "ore settimanali": "weekly_hours", "iban": "bank_account",
        "ccnl": "collective_agreement", "livello": "level", "premio": "bonus", "straordinari": "overtime",
    },
}

RULES_START = date(2026, 1, 1)
_HISTORY = {"field": "base_salary"}
# Synthetic values, not verified against official sources (design 7.2 country notes).
SEED_RULES: list[tuple[str, str, dict, dict | None]] = [
    *[("CO", "required_field", {"field": f, "applies_to": "all"}, None)
      for f in ("national_id", "base_salary", "bank_code", "bank_account_type", "bank_account")],
    ("CO", "required_field", {"field": "start_date", "applies_to": "joiners"}, None),
    ("CO", "national_id", {"validator": "co_cedula"}, None),
    ("CO", "bank_account", {"validator": "co_bank_account"}, None),
    *[("CO", "critical_field", {"field": f}, None)
      for f in ("employee_id", "national_id", "bank_account", "bank_code")],
    ("CO", "min_monthly_pay", {"amount": "1750000", "currency": "COP", "full_time_hours": "42"}, None),
    ("CO", "outside_history", {**_HISTORY, "widen": "0.20"}, None),
    ("CO", "change_above", {**_HISTORY, "percent": "25"}, None),
    *[("IT", "required_field", {"field": f, "applies_to": "all"}, None)
      for f in ("national_id", "base_salary", "bank_account")],
    *[("IT", "required_field", {"field": f, "applies_to": "joiners"}, None)
      for f in ("start_date", "collective_agreement", "level")],
    ("IT", "national_id", {"validator": "codice_fiscale"}, None),
    ("IT", "bank_account", {"validator": "iban"}, None),
    *[("IT", "critical_field", {"field": f}, None) for f in ("employee_id", "national_id", "bank_account")],
    *[("IT", "min_monthly_pay", {"amount": amount, "currency": "EUR", "full_time_hours": "40"},
       {"collective_agreement": "CCNL Commercio", "level": level})
      for level, amount in (("2", "1850.00"), ("3", "1750.00"), ("4", "1650.00"), ("5", "1550.00"))],
    ("IT", "outside_history", {**_HISTORY, "widen": "0.20"}, None),
    ("IT", "change_above", {**_HISTORY, "percent": "25"}, None),
]


def employees_of(client_id: str) -> list[dict[str, str]]:
    """The seeded employees of a client: the same list for the seed and for the demo files."""
    for index, (known_id, _, country) in enumerate(CLIENTS):
        if known_id == client_id:
            return make_employees(country, EMPLOYEES_PER_CLIENT, seed=index)
    raise LookupError(client_id)


def cycle_rows(client_id: str, period: date) -> list[dict[str, str]]:
    """The employees of a client who had started by the end of the period, with the pay of the period."""
    country = next(c for known_id, _, c in CLIENTS if known_id == client_id)
    next_month = date(period.year + period.month // 12, period.month % 12 + 1, 1)
    rows = [r for r in employees_of(client_id) if date.fromisoformat(r["start_date"]) < next_month]
    pay = make_pay(country, [row["employee_id"] for row in rows], period)
    return [{**row, **pay.get(row["employee_id"], {})} for row in rows]


def seed() -> None:
    """Seeds the directory (clients, users, access), then each client's data key and approved cycle."""
    with owner_connect() as conn, conn.cursor() as cur:
        cur.executemany("insert into app.clients (id, name, country) values (%s, %s, %s)", CLIENTS)
        cur.executemany("insert into app.users (id) values (%s)", [(user,) for user in USERS])
        cur.executemany("insert into app.user_clients (user_id, client_id) values (%s, %s)", USER_CLIENTS)
        cur.executemany(
            "insert into control.header_dictionary (country, header, target) values (%s, %s, %s)",
            [(country, header, target) for country, headers in HEADER_DICTIONARY.items() for header, target in headers.items()],
        )
        for country, check, params, scope in SEED_RULES:
            rule_id = add_rule(conn, country=country, check=check, params=params, scope=scope,
                               effective_from=RULES_START, created_by="ana")
            approve_rule(conn, rule_id, "bruno")

    # Client rows go through pp_app on purpose, so the row-level security WITH CHECK runs on the seed too.
    for client_id, _, _ in CLIENTS:
        with client_transaction(client_id) as conn, conn.cursor() as cur:
            cur.execute(
                "insert into app.client_keys (client_id, wrapped_key) values (%s, %s)",
                (client_id, new_wrapped_data_key()),
            )
            cipher = client_cipher(conn, client_id)
            cur.executemany(
                "insert into app.approved_cycle_rows (client_id, period, employee_id, payload)"
                " values (%s, %s, %s, %s)",
                [
                    (client_id, period, row["employee_id"], seal_json(cipher, row))
                    for period in SEEDED_PERIODS
                    for row in cycle_rows(client_id, period)
                ],
            )
