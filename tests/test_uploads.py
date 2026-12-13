import json
import logging
from datetime import date
from uuid import UUID, uuid4

import httpx2
import openai
import psycopg
import pytest

from payrollpilot.crypto import client_cipher
from payrollpilot.db import app_connect, client_transaction, owner_connect
from payrollpilot.uploads import client_of_upload, create_upload, latest_status

pytestmark = pytest.mark.usefixtures("fresh_db")


def new_upload(client_id="co-andes", data=b"a;b\n1;2\n", file_format="csv", sheet=None) -> UUID:
    with client_transaction(client_id) as conn:
        return create_upload(conn, client_id, date(2026, 12, 1), "ana", file_format, sheet, data)


def test_upload_stores_the_file_encrypted():
    upload_id = new_upload(data=b"Cedula;Nombres\n12345678;Andres\n")
    with owner_connect() as conn:
        token = conn.execute("select file from app.upload_rounds where upload_id = %s", (upload_id,)).fetchone()[0]
    assert b"12345678" not in token
    with client_transaction("co-andes") as conn:
        assert client_cipher(conn, "co-andes").decrypt(token) == b"Cedula;Nombres\n12345678;Andres\n"


def test_new_upload_is_received_and_found_through_the_directory():
    upload_id = new_upload()
    assert client_of_upload(upload_id) == "co-andes"
    with client_transaction("co-andes") as conn:
        assert latest_status(conn, upload_id, 1) == "received"


def test_unknown_upload_has_no_client():
    assert client_of_upload(uuid4()) is None


def test_directory_and_upload_must_name_the_same_client():
    upload_id = uuid4()
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with client_transaction("co-andes") as conn:
            conn.execute("insert into app.upload_clients (upload_id, client_id) values (%s, 'it-lumen')", (upload_id,))
            conn.execute(
                "insert into app.uploads (upload_id, client_id, period, uploaded_by)"
                " values (%s, 'co-andes', '2026-12-01', 'ana')",
                (upload_id,),
            )


def test_header_dictionary_is_seeded():
    with app_connect() as conn:
        assert conn.execute(
            "select target from control.header_dictionary where country = 'IT' and header = 'codice fiscale'"
        ).fetchone() == ("national_id",)


# --- The matching job and the confirmation (plan 2, Task 4) ---

from payrollpilot.demo_files import payroll_file  # noqa: E402
from payrollpilot.seed import cycle_rows, employees_of  # noqa: E402
from payrollpilot.uploads import (  # noqa: E402
    MappingRejected, RoundStateConflict, add_round, choose_header_row, confirm_mapping, latest_round, match_round,
    round_match,
)

DEC = date(2026, 12, 1)


def upload_demo_file(client_id, period=date(2026, 12, 1)) -> UUID:
    data, file_format = payroll_file(client_id, employees_of(client_id), period)
    with client_transaction(client_id) as conn:
        return create_upload(conn, client_id, period, "ana", file_format, None, data)


def awaiting(client_id="it-lumen"):
    upload_id = upload_demo_file(client_id)
    match_round(upload_id, 1)
    with client_transaction(client_id) as conn:
        match = round_match(conn, upload_id, 1)
    decisions = {p.entry: p.target or "base_salary" for p in match.proposals if p.needs_confirmation}
    return upload_id, decisions


def confirm(upload_id, decisions, client_id="it-lumen"):
    with client_transaction(client_id) as conn:
        return confirm_mapping(conn, client_id, upload_id, 1, "ana", decisions)


def rejected(upload_id, decisions, client_id="it-lumen") -> list[str]:
    with pytest.raises(MappingRejected) as error, client_transaction(client_id) as conn:
        confirm_mapping(conn, client_id, upload_id, 1, "ana", decisions)
    return error.value.reasons


def test_first_file_of_a_client_waits_for_mapping_with_dictionary_proposals():
    upload_id = upload_demo_file("it-lumen")
    match_round(upload_id, 1)
    with client_transaction("it-lumen") as conn:
        assert latest_status(conn, upload_id, 1) == "awaiting_mapping"
        match = round_match(conn, upload_id, 1)
    assert (match.tier, match.header_row) == ("new", 2)
    targets = {p.header: p.target for p in match.proposals}
    assert targets["Codice fiscale"] == "national_id"
    assert targets["Retribuzione lorda"] is None


def test_running_the_job_twice_changes_nothing():
    upload_id = upload_demo_file("it-lumen")
    match_round(upload_id, 1)
    match_round(upload_id, 1)
    with owner_connect() as conn:
        assert conn.execute(
            "select count(*) from app.round_matches where upload_id = %s", (upload_id,)
        ).fetchone() == (1,)
        assert conn.execute(
            "select status from app.upload_events where upload_id = %s order by created_at", (upload_id,)
        ).fetchall() == [("received",), ("awaiting_mapping",)]


def test_confirmed_mapping_makes_the_next_file_an_exact_match():
    upload_id, decisions = awaiting()
    mapping_id, version = confirm(upload_id, decisions)
    assert version == 1
    second = upload_demo_file("it-lumen", date(2027, 1, 1))
    match_round(second, 1)
    with client_transaction("it-lumen") as conn:
        assert latest_status(conn, second, 1) == "checking"
        match = round_match(conn, second, 1)
        assert (match.tier, match.mapping_id, match.mapping_version) == ("exact", mapping_id, 1)
        assert conn.execute(
            "select mapping_id, mapping_version from app.round_mappings where upload_id = %s", (second,)
        ).fetchone() == (mapping_id, 1)


def test_renamed_header_is_a_close_match_and_confirms_a_new_version():
    upload_id, decisions = awaiting("co-andes")
    mapping_id, _ = confirm(upload_id, decisions, "co-andes")
    data, _ = payroll_file("co-andes", employees_of("co-andes"), date(2027, 1, 1))
    renamed = data.replace("Ret. mensual".encode(), b"Salario mensual")
    with client_transaction("co-andes") as conn:
        second = create_upload(conn, "co-andes", date(2027, 1, 1), "ana", "csv", None, renamed)
    match_round(second, 1)
    with client_transaction("co-andes") as conn:
        match = round_match(conn, second, 1)
        assert match.tier == "close"
        assert [p.header for p in match.proposals if p.needs_confirmation] == ["Salario mensual"]
        assert match.missing == {"ret mensual": "base_salary"}
        assert confirm_mapping(conn, "co-andes", second, 1, "ana", {"salario mensual": "base_salary"}) == (mapping_id, 2)


def test_confirmation_needs_a_decision_for_every_changed_column():
    upload_id, decisions = awaiting()
    del decisions["retribuzione lorda"]
    assert rejected(upload_id, decisions) == ["no decision for column 'Retribuzione lorda'"]


def test_confirmation_rejects_unknown_columns_and_targets():
    upload_id, decisions = awaiting()
    assert rejected(upload_id, decisions | {"nota": "bonus"}) == ["'nota' is not a column of this file"]
    assert rejected(upload_id, decisions | {"retribuzione lorda": "salary"}) == ["'salary' is not an allowed target"]


def test_confirmation_rejects_a_target_used_twice():
    upload_id, decisions = awaiting()
    assert rejected(upload_id, decisions | {"retribuzione lorda": "national_id"}) == [
        "target 'national_id' is used by more than one column"
    ]


def test_confirmation_needs_the_employee_id():
    upload_id, decisions = awaiting()
    assert rejected(upload_id, decisions | {"matricola": "ignore"}) == ["no column is mapped to 'employee_id'"]


def test_ignore_may_repeat():
    upload_id, decisions = awaiting()
    assert confirm(upload_id, decisions | {"nome": "ignore", "cognome": "ignore"})[1] == 1


def test_confirmation_outside_awaiting_mapping_is_a_conflict():
    upload_id, decisions = awaiting()
    confirm(upload_id, decisions)
    with pytest.raises(RoundStateConflict):
        confirm(upload_id, decisions)


def test_file_without_a_header_row_waits_for_the_user():
    upload_id = new_upload(data=b"1;2;3\n4;5;6\n")
    match_round(upload_id, 1)
    with client_transaction("co-andes") as conn:
        assert latest_status(conn, upload_id, 1) == "awaiting_header_row"
        choose_header_row(conn, "co-andes", upload_id, 1, "ana", 0)
        assert latest_status(conn, upload_id, 1) == "header_row_chosen"
    match_round(upload_id, 1)
    with client_transaction("co-andes") as conn:
        assert latest_status(conn, upload_id, 1) == "awaiting_mapping"
        assert round_match(conn, upload_id, 1).header_row == 0


def test_chosen_header_row_must_exist():
    upload_id = new_upload(data=b"1;2;3\n4;5;6\n")
    match_round(upload_id, 1)
    with pytest.raises(MappingRejected) as error, client_transaction("co-andes") as conn:
        choose_header_row(conn, "co-andes", upload_id, 1, "ana", 5)
    assert error.value.reasons == ["row 5 is not one of the first rows of the file"]


def test_chosen_header_row_must_have_header_text():
    upload_id = new_upload(data=b";;\n1;2;3\n")
    match_round(upload_id, 1)
    with pytest.raises(MappingRejected) as error, client_transaction("co-andes") as conn:
        choose_header_row(conn, "co-andes", upload_id, 1, "ana", 0)
    assert error.value.reasons == ["row 0 has no header text"]


def test_unreadable_file_ends_in_unreadable_and_logs_the_error_type_only(caplog):
    caplog.set_level(logging.INFO)
    secret = b"IT60X0542811101000000123456"
    upload_id = new_upload(data=b'Matricola;IBAN\nM1;"' + secret * 6000 + b"\n")  # an unclosed quote
    match_round(upload_id, 1)
    with client_transaction("co-andes") as conn:
        assert latest_status(conn, upload_id, 1) == "unreadable"
    assert f"unreadable file upload_id={upload_id} round=1" in caplog.text
    assert secret.decode() not in caplog.text


def test_file_without_any_header_text_is_unreadable():
    upload_id = new_upload(data=b"\n")
    match_round(upload_id, 1)
    with client_transaction("co-andes") as conn:
        assert latest_status(conn, upload_id, 1) == "unreadable"


# --- The model in the matching job (plan 3, Task 4) ---

def model_calls(upload_id):
    with owner_connect() as conn:
        return conn.execute(
            "select model, outcome from app.model_calls where upload_id = %s order by created_at", (upload_id,)
        ).fetchall()


def test_model_proposals_reach_the_mapping(model):
    model.answers = {"Retribuzione lorda": "base_salary"}
    upload_id = upload_demo_file("it-lumen")
    match_round(upload_id, 1)
    with client_transaction("it-lumen") as conn:
        assert latest_status(conn, upload_id, 1) == "awaiting_mapping"
        proposals = {p.header: p for p in round_match(conn, upload_id, 1).proposals}
    salary = proposals["Retribuzione lorda"]
    assert (salary.target, salary.source, salary.reason, salary.strong, salary.needs_confirmation) == (
        "base_salary", "model", "fake", True, True,
    )
    assert (proposals["Codice fiscale"].source, proposals["Codice fiscale"].strong) == ("dictionary", True)
    assert model_calls(upload_id) == [("test/fast-fake", "answered")]


def test_no_model_call_when_code_resolves_every_column(model):
    known = new_upload(data="Código empleado;Nombres;Apellidos\nEMP0001;Ana;Gómez\n".encode())
    match_round(known, 1)
    first, decisions = awaiting()
    confirm(first, decisions)
    second = upload_demo_file("it-lumen", date(2027, 1, 1))
    match_round(second, 1)
    assert len(model.calls) == 1  # the first it-lumen file only; the known file and the exact match need no model
    with client_transaction("co-andes") as conn:
        assert latest_status(conn, known, 1) == "awaiting_mapping"


def test_failed_model_call_still_reaches_awaiting_mapping(model, caplog):
    caplog.set_level(logging.INFO)
    model.error = openai.APIConnectionError(request=httpx2.Request("POST", "https://openrouter.ai/api/v1/chat/completions"))
    upload_id = upload_demo_file("it-lumen")
    match_round(upload_id, 1)
    with client_transaction("it-lumen") as conn:
        assert latest_status(conn, upload_id, 1) == "awaiting_mapping"
        assert {p.header: p.target for p in round_match(conn, upload_id, 1).proposals}["Retribuzione lorda"] is None
    assert model_calls(upload_id) == [("test/fast", "failed")]
    assert f"model call upload_id={upload_id} round=1 model=test/fast outcome=failed error=APIConnectionError" in caplog.text
    assert "Retribuzione" not in caplog.text


def test_missing_model_setting_still_reaches_awaiting_mapping(monkeypatch):
    # A KeyError after transaction 1 left the round in `received` with no call row (final review I1).
    monkeypatch.delenv("OPENROUTER_FAST_MODEL")
    upload_id = upload_demo_file("it-lumen")
    match_round(upload_id, 1)
    with client_transaction("it-lumen") as conn:
        assert latest_status(conn, upload_id, 1) == "awaiting_mapping"
    assert len(model_calls(upload_id)) == 1


def test_second_delivery_during_the_model_call_writes_one_match(model):
    # A job that holds the round lock during the call makes this test hang: the second job waits for the lock.
    upload_id = upload_demo_file("it-lumen")
    model.during_call = lambda: match_round(upload_id, 1)
    match_round(upload_id, 1)
    with owner_connect() as conn:
        assert conn.execute(
            "select count(*) from app.round_matches where upload_id = %s", (upload_id,)
        ).fetchone() == (1,)
        assert conn.execute(
            "select status from app.upload_events where upload_id = %s order by created_at", (upload_id,)
        ).fetchall() == [("received",), ("awaiting_mapping",)]
    assert len(model_calls(upload_id)) == 2


def test_confirmation_is_refused_while_the_model_runs(model):
    upload_id = upload_demo_file("it-lumen")
    refused = []

    def confirm_now():
        with pytest.raises(RoundStateConflict), client_transaction("it-lumen") as conn:
            confirm_mapping(conn, "it-lumen", upload_id, 1, "ana", {})
        refused.append(True)

    model.during_call = confirm_now
    match_round(upload_id, 1)
    assert refused == [True]


@pytest.mark.parametrize("client_id", ["co-andes", "it-lumen"])
def test_no_cell_value_reaches_the_model(model, monkeypatch, client_id):
    # Design 9.2 step 4 and 9.6. Without the dictionary, every column of the demo file goes to the model.
    monkeypatch.setattr("payrollpilot.uploads._header_dictionary", lambda conn, client: {})
    upload_id = upload_demo_file(client_id)
    match_round(upload_id, 1)
    sent = "\n".join(message["content"] for _, messages in model.calls for message in messages)
    assert len(json.loads(model.calls[0][1][1]["content"])["columns"]) == 12  # the demo file has the bonus and overtime columns, empty
    employees = employees_of(client_id)
    fields = ("employee_id", "first_name", "last_name", "national_id", "bank_account", "base_salary", "start_date")
    values = {row[field] for row in employees for field in fields}
    values |= {str(float(row["base_salary"])) for row in employees}  # as openpyxl reads a typed cell
    values |= {date.fromisoformat(row["start_date"]).strftime("%d/%m/%Y") for row in employees}  # as the CSV writes it
    assert sorted(value for value in values if value in sent) == []


def test_a_model_answer_outside_the_history_band_stays_unknown(model):
    model.answers = {"Retribuzione lorda": "base_salary"}
    rows = [r | {"base_salary": str(round(float(r["base_salary"]) / 1000, 2))} for r in employees_of("it-lumen")]
    data, file_format = payroll_file("it-lumen", rows, date(2026, 12, 1))
    with client_transaction("it-lumen") as conn:
        upload_id = create_upload(conn, "it-lumen", date(2026, 12, 1), "ana", file_format, None, data)
    match_round(upload_id, 1)
    with client_transaction("it-lumen") as conn:
        salary = {p.header: p for p in round_match(conn, upload_id, 1).proposals}["Retribuzione lorda"]
    assert salary.target is None
    assert salary.reason.startswith("The values do not fit this client's history of base_salary: median ")


def test_a_model_answer_inside_the_band_stays_a_proposal(model):
    model.answers = {"Retribuzione lorda": "base_salary"}
    upload_id = upload_demo_file("it-lumen")
    match_round(upload_id, 1)
    with client_transaction("it-lumen") as conn:
        salary = {p.header: p for p in round_match(conn, upload_id, 1).proposals}["Retribuzione lorda"]
    assert (salary.target, salary.source) == ("base_salary", "model")


def test_rounds_follow_each_other():
    data, file_format = payroll_file("co-andes", cycle_rows("co-andes", DEC), DEC)
    with client_transaction("co-andes") as conn:
        upload_id = create_upload(conn, "co-andes", DEC, "ana", file_format, None, data)
        assert [add_round(conn, "co-andes", upload_id, "ana", file_format, None, data) for _ in range(2)] == [2, 3]
        assert (latest_round(conn, upload_id), latest_status(conn, upload_id, 3)) == (3, "received")
