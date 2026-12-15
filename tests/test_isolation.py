import json
import logging

import psycopg
import pytest
from cryptography.fernet import InvalidToken

from payrollpilot.crypto import client_cipher
from payrollpilot.db import app_connect, client_transaction, owner_connect
from payrollpilot.rebuild_db import rebuild_db
from payrollpilot.seed import BASELINE_PERIOD

pytestmark = pytest.mark.usefixtures("fresh_db")


def test_client_sees_only_its_own_rows():
    with client_transaction("co-andes") as conn:
        assert conn.execute(
            "select client_id, count(*) from app.approved_cycle_rows where period = %s group by client_id",
            (BASELINE_PERIOD,),
        ).fetchall() == [("co-andes", 20)]


def test_without_client_context_no_client_rows_are_visible():
    with app_connect() as conn:
        for table in ("app.client_keys", "app.approved_cycle_rows"):
            assert conn.execute(f"select count(*) from {table}").fetchone() == (0,)


def test_commit_inside_client_transaction_ends_the_client_context():
    with client_transaction("co-andes") as conn:
        conn.commit()
        assert conn.execute("select count(*) from app.approved_cycle_rows").fetchone() == (0,)


def test_insert_for_another_client_is_rejected():
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with client_transaction("co-andes") as conn:
            conn.execute(
                "insert into app.approved_cycle_rows (client_id, period, employee_id, payload)"
                " values ('it-lumen', '2026-11-01', 'X1', 'x')"
            )


def test_client_cannot_load_another_clients_key():
    with client_transaction("co-andes") as conn, pytest.raises(LookupError):
        client_cipher(conn, "it-lumen")


def test_personal_values_are_stored_as_ciphertext():
    with client_transaction("it-lumen") as conn:
        cipher = client_cipher(conn, "it-lumen")
        tokens = [p for (p,) in conn.execute("select payload from app.approved_cycle_rows")]
    for token in tokens:
        row = json.loads(cipher.decrypt(token))
        for value in (row["national_id"], row["bank_account"], row["last_name"], row["base_salary"]):
            assert value.encode() not in token


def test_rows_of_another_client_cannot_be_decrypted():
    # A query bug: the owner role bypasses row-level security and returns another client's rows.
    with owner_connect() as conn:
        lumen_tokens = [
            p for (p,) in conn.execute("select payload from app.approved_cycle_rows where client_id = 'it-lumen'")
        ]
    with client_transaction("co-andes") as conn:
        andes = client_cipher(conn, "co-andes")
    assert lumen_tokens
    for token in lumen_tokens:
        with pytest.raises(InvalidToken):
            andes.decrypt(token)


def test_key_unwrap_is_logged_with_the_client_id_only(caplog):
    caplog.set_level(logging.INFO, logger="payrollpilot.crypto")
    with client_transaction("co-andes") as conn:
        client_cipher(conn, "co-andes")
    assert [r.getMessage() for r in caplog.records] == ["unwrapped data key client_id=co-andes"]


def test_rebuild_is_repeatable():
    rebuild_db()
    with owner_connect() as conn:
        assert conn.execute(
            "select client_id, count(*) from app.approved_cycle_rows where period = %s group by client_id order by 1",
            (BASELINE_PERIOD,),
        ).fetchall() == [("co-andes", 20), ("it-lumen", 20)]
