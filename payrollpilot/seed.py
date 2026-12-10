from datetime import date

from payrollpilot.crypto import client_cipher, new_wrapped_data_key, seal_json
from payrollpilot.db import client_transaction, owner_connect
from payrollpilot.synthetic import make_employees

CLIENTS = [("co-andes", "Andes Alimentos S.A.S.", "CO"), ("it-lumen", "Lumen Design S.r.l.", "IT")]
USERS = ["ana", "bruno"]
USER_CLIENTS = [("ana", "co-andes"), ("ana", "it-lumen"), ("bruno", "co-andes")]
BASELINE_PERIOD = date(2026, 11, 1)
EMPLOYEES_PER_CLIENT = 20
# Generic headers per country, in cleaned form (decision 40). The salary headers are left out on purpose, so the model
# runs in demo cycle 1.
HEADER_DICTIONARY = {
    "CO": {
        "codigo empleado": "employee_id", "nombres": "first_name", "apellidos": "last_name", "cedula": "national_id",
        "fecha de ingreso": "start_date", "horas semanales": "weekly_hours", "banco": "bank_code",
        "tipo de cuenta": "bank_account_type", "numero de cuenta": "bank_account",
    },
    "IT": {
        "matricola": "employee_id", "nome": "first_name", "cognome": "last_name", "codice fiscale": "national_id",
        "data assunzione": "start_date", "ore settimanali": "weekly_hours", "iban": "bank_account",
        "ccnl": "collective_agreement", "livello": "level",
    },
}


def employees_of(client_id: str) -> list[dict[str, str]]:
    """The seeded employees of a client: the same list for the seed and for the demo files."""
    for index, (known_id, _, country) in enumerate(CLIENTS):
        if known_id == client_id:
            return make_employees(country, EMPLOYEES_PER_CLIENT, seed=index)
    raise LookupError(client_id)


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
                    (client_id, BASELINE_PERIOD, row["employee_id"], seal_json(cipher, row))
                    for row in employees_of(client_id)
                ],
            )
