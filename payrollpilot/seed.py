import json
from datetime import date

from payrollpilot.crypto import client_cipher, new_wrapped_data_key
from payrollpilot.db import client_transaction, owner_connect
from payrollpilot.synthetic import make_employees

CLIENTS = [("co-andes", "Andes Alimentos S.A.S.", "CO"), ("it-lumen", "Lumen Design S.r.l.", "IT")]
USERS = ["ana", "bruno"]
USER_CLIENTS = [("ana", "co-andes"), ("ana", "it-lumen"), ("bruno", "co-andes")]
BASELINE_PERIOD = date(2026, 11, 1)
EMPLOYEES_PER_CLIENT = 20


def seed() -> None:
    """Seeds the directory (clients, users, access), then each client's data key and approved cycle."""
    with owner_connect() as conn, conn.cursor() as cur:
        cur.executemany("insert into app.clients (id, name, country) values (%s, %s, %s)", CLIENTS)
        cur.executemany("insert into app.users (id) values (%s)", [(user,) for user in USERS])
        cur.executemany("insert into app.user_clients (user_id, client_id) values (%s, %s)", USER_CLIENTS)

    # Client rows go through pp_app on purpose, so the row-level security WITH CHECK runs on the seed too.
    for index, (client_id, _, country) in enumerate(CLIENTS):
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
                    (client_id, BASELINE_PERIOD, row["employee_id"], cipher.encrypt(json.dumps(row).encode()))
                    for row in make_employees(country, EMPLOYEES_PER_CLIENT, seed=index)
                ],
            )
