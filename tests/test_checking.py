import logging
import traceback
from datetime import date

import psycopg
import pytest

from payrollpilot.checking import check_round, round_findings
from payrollpilot.db import client_transaction, owner_connect
from payrollpilot.demo_files import payroll_file
from payrollpilot.seed import cycle_rows
from payrollpilot.uploads import confirm_mapping, create_upload, latest_status, match_round, round_match

pytestmark = pytest.mark.usefixtures("fresh_db")
DEC = date(2026, 12, 1)


def demo(client_id, rows=None):
    return payroll_file(client_id, rows or cycle_rows(client_id, DEC), DEC)


@pytest.mark.parametrize("client_id", ["co-andes", "it-lumen"])
def test_clean_demo_files_give_no_findings(checked_upload, client_id):
    # Review Focus 1: the first acceptance test. A false change here blocks every sign-off.
    upload_id = checked_upload(client_id, *demo(client_id))
    with client_transaction(client_id) as conn:
        assert latest_status(conn, upload_id, 1) == "in_review"
        assert round_findings(conn, client_id, upload_id, 1).findings == []


def test_findings_are_stored_encrypted_and_logged_as_counts(checked_upload, caplog):
    caplog.set_level(logging.INFO)
    rows = cycle_rows("co-andes", DEC)
    rows[2] = rows[2] | {"base_salary": str(int(rows[2]["base_salary"]) * 10)}
    upload_id = checked_upload("co-andes", *demo("co-andes", rows))
    with client_transaction("co-andes") as conn:
        stored = round_findings(conn, "co-andes", upload_id, 1)
    assert {f.check for f in stored.findings} == {"outside_history", "change_above"}
    assert all(f.id for f in stored.findings)
    assert (
        f"checks upload_id={upload_id} round=1 mapping_version=1 blocking=0 awaiting_approval=0 warning=2"
        in caplog.text
    )
    assert rows[2]["base_salary"] not in caplog.text
    with owner_connect() as conn:
        payload = conn.execute("select payload from app.round_checks where upload_id = %s", (upload_id,)).fetchone()[0]
    assert b"outside_history" not in bytes(payload)


def test_running_the_check_job_twice_changes_nothing(checked_upload):
    upload_id = checked_upload("it-lumen", *demo("it-lumen"))
    check_round(upload_id, 1)
    with owner_connect() as conn:
        assert conn.execute(
            "select count(*) from app.round_checks where upload_id = %s", (upload_id,)
        ).fetchone() == (1,)
        assert [s for (s,) in conn.execute(
            "select status from app.upload_events where upload_id = %s order by created_at", (upload_id,)
        )][-2:] == ["checking", "in_review"]


def test_an_unexpected_error_marks_the_round_check_failed(checked_upload, monkeypatch, caplog):
    def broken(*args):
        raise RuntimeError("1800000 in row 3")  # a message that quotes a value

    monkeypatch.setattr("payrollpilot.checking.run_checks", broken)
    upload_id = checked_upload("co-andes", *demo("co-andes"))
    with client_transaction("co-andes") as conn:
        assert latest_status(conn, upload_id, 1) == "check_failed"
    assert f"check failed upload_id={upload_id} round=1 error=RuntimeError" in caplog.text
    assert "1800000" not in caplog.text


def test_a_failing_recovery_does_not_chain_the_original_error(monkeypatch):
    def broken_check(*args):
        raise RuntimeError("1800000 in row 3")  # a message that quotes a value

    def broken_recovery(*args):
        raise psycopg.OperationalError("db down")

    data, file_format = demo("co-andes")
    with client_transaction("co-andes") as conn:
        upload_id = create_upload(conn, "co-andes", DEC, "ana", file_format, None, data)
    match_round(upload_id, 1)
    with client_transaction("co-andes") as conn:
        proposals = round_match(conn, upload_id, 1).proposals
        decisions = {p.entry: p.target or "base_salary" for p in proposals if p.needs_confirmation}
        if decisions:
            confirm_mapping(conn, "co-andes", upload_id, 1, "ana", decisions)
    monkeypatch.setattr("payrollpilot.checking.run_checks", broken_check)
    monkeypatch.setattr("payrollpilot.checking.record_status", broken_recovery)
    with pytest.raises(psycopg.OperationalError) as error:
        check_round(upload_id, 1)
    # Celery logs the traceback, and a chained context would carry the first message.
    assert error.value.__context__ is None
    assert "1800000" not in "".join(traceback.format_exception(error.value))
