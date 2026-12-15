import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from payrollpilot.api import app
from payrollpilot.checking import check_round, round_findings
from payrollpilot.crypto import client_cipher
from payrollpilot.db import client_transaction, owner_connect
from payrollpilot.demo_files import payroll_file, scenario_rows
from payrollpilot.seed import cycle_rows
from payrollpilot.signoff import change_set, next_cycle, sign_off
from payrollpilot.snapshot import approved_cycles, baseline_from, read_snapshot
from payrollpilot.uploads import remap_round

pytestmark = pytest.mark.usefixtures("fresh_db")
api = TestClient(app)
ANA = {"X-User-Id": "ana"}
NOV, DEC, JAN, FEB = date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)


def screen(upload_id):
    return api.get(f"/uploads/{upload_id}/sign-off", headers=ANA).json()


def sign(upload_id, round_no, version=1):
    return api.post(f"/uploads/{upload_id}/sign-off", headers=ANA, json={"round": round_no, "mapping_version": version})


def andes(round_no=1, period=DEC):
    return payroll_file("co-andes", scenario_rows(period, round_no), period)


def signed_december(checked_upload, next_round, workbook_of):
    upload_id = checked_upload("co-andes", *andes())
    next_round("co-andes", upload_id, workbook_of(*andes(round_no=2), marker=f"{upload_id}:1"), "xlsx")
    return upload_id, sign(upload_id, 2)


def test_the_sign_off_records_the_signed_round(checked_upload, next_round, workbook_of, telemetry_data):
    _, response = signed_december(checked_upload, next_round, workbook_of)
    assert response.status_code == 201
    [point] = telemetry_data.collect()["payrollpilot.signoff.rounds"]
    assert (point.count, point.sum) == (1, 2)


def test_change_set_events_and_the_next_cycle():
    baseline = baseline_from({NOV: [
        {"employee_id": "E1", "base_salary": "100", "bank_account": "111", "bonus": "5"},
        {"employee_id": "E2", "base_salary": "200", "bank_account": "222"},
        {"employee_id": "E3", "base_salary": "300", "bank_account": "333"},
        {"employee_id": "E4", "base_salary": "400", "bank_account": "444"},
    ]})
    snapshot = read_snapshot(
        [["Id", "Salary", "Bank", "Bonus"], ["E1", "150", "", "7"], ["E2", "200", "222", ""], ["E9", "90", "999", ""]],
        0, {"id": "employee_id", "salary": "base_salary", "bank": "bank_account", "bonus": "bonus"}, {},
    )
    assert change_set(snapshot, baseline, ["E4"], DEC) == [
        {"type": "change", "employee_id": "E1", "field": "base_salary", "old": "100", "new": "150",
         "effective_date": "2026-12-01"},
        {"type": "payment", "employee_id": "E1", "field": "bonus", "amount": "7", "effective_date": "2026-12-01"},
        {"type": "leaver", "employee_id": "E4", "end_date": "2026-12-31", "end_date_assumed": True},
        {"type": "joiner", "employee_id": "E9", "values": {"base_salary": "90", "bank_account": "999"},
         "effective_date": "2026-12-01"},
    ]
    assert next_cycle(snapshot, baseline, ["E4"]) == [
        {"employee_id": "E1", "base_salary": "150", "bank_account": "111", "bonus": "7"},  # empty bank keeps 111
        {"employee_id": "E2", "base_salary": "200", "bank_account": "222"},
        {"employee_id": "E3", "base_salary": "300", "bank_account": "333"},  # an open possible leaver stays
        {"employee_id": "E9", "base_salary": "90", "bank_account": "999"},
    ]


def test_a_critical_change_refuses_the_sign_off(checked_upload):
    upload_id = checked_upload("co-andes", *andes())
    view = screen(upload_id)
    assert (view["round"], view["mapping_version"], view["can_sign_off"]) == (1, 1, False)
    assert view["refusals"] == ["Critical changes wait for a second approval: 1."]
    response = sign(upload_id, 1)
    assert (response.status_code, response.json()["detail"]) == (409, view["refusals"])


def test_a_blocking_finding_refuses_the_sign_off(checked_upload):
    rows = cycle_rows("co-andes", DEC)
    rows[4] = rows[4] | {"national_id": "12AB"}
    upload_id = checked_upload("co-andes", *payroll_file("co-andes", rows, DEC))
    assert screen(upload_id)["refusals"] == ["Blocking findings are open: 1."]


def test_the_request_names_the_latest_round_and_mapping_version(checked_upload, next_round):
    clean = payroll_file("co-andes", cycle_rows("co-andes", DEC), DEC)
    upload_id = checked_upload("co-andes", *clean)
    next_round("co-andes", upload_id, *clean)
    assert sign(upload_id, 1).json()["detail"] == ["Round 1 is not the latest round."]
    assert sign(upload_id, 2, version=9).json()["detail"] == [
        "Mapping version 9 is not the latest. Read the sign-off screen again."
    ]


def test_signing_writes_the_change_set_and_the_next_approved_cycle(checked_upload, next_round, workbook_of):
    upload_id, response = signed_december(checked_upload, next_round, workbook_of)
    assert (response.status_code, response.json()) == (
        201, {"round": 2, "status": "signed_off", "open_warnings": 2, "kept_values": 1},
    )
    view = api.get(f"/uploads/{upload_id}/change-set", headers=ANA).json()
    assert (view["period"], view["round"], view["signed_by"]) == ("2026-12", 2, "ana")
    assert {(e["type"], e["employee_id"]) for e in view["events"] if e["type"] != "payment"} == {
        ("change", "EMP0004"), ("joiner", "EMP0021"), ("leaver", "EMP0010"),
    }
    with client_transaction("co-andes") as conn:
        ids = [i for (i,) in conn.execute(
            "select employee_id from app.approved_cycle_rows where period = %s order by employee_id", (DEC,))]
    assert len(ids) == 20 and "EMP0010" not in ids and "EMP0021" in ids


def test_after_the_sign_off_the_upload_and_the_period_are_closed(checked_upload, next_round, workbook_of):
    # Review Focus 5.
    upload_id, _ = signed_december(checked_upload, next_round, workbook_of)
    assert sign(upload_id, 2).json()["detail"] == [
        "The round is signed_off, not in review.",
        "The period 2026-12 is at or before the last approved cycle, 2026-12.",
    ]
    data, file_format = andes()
    rounds = api.post(f"/uploads/{upload_id}/rounds", headers=ANA, files={"file": (f"a.{file_format}", data)})
    assert rounds.status_code == 409
    again = api.post("/clients/co-andes/uploads", headers=ANA, data={"period": "2026-12"},
                     files={"file": (f"a.{file_format}", data)})
    assert again.status_code == 409


def test_a_clean_january_after_a_signed_december_has_no_findings(checked_upload, next_round, workbook_of):
    signed_december(checked_upload, next_round, workbook_of)
    january = checked_upload("co-andes", *andes(period=JAN), period=JAN)
    with client_transaction("co-andes") as conn:
        found = round_findings(conn, "co-andes", january, 1)
    assert (found.findings, found.baseline_period) == ([], DEC)


def test_a_changed_baseline_refuses_the_sign_off(checked_upload, next_round, workbook_of):
    january = checked_upload("co-andes", *andes(period=JAN), period=JAN)  # checked against November
    signed_december(checked_upload, next_round, workbook_of)
    assert screen(january)["refusals"] == [
        "The last approved cycle changed after the checks. Upload the file again as a new round."
    ]


def test_an_open_earlier_period_refuses_the_sign_off(checked_upload, next_round, workbook_of):
    february, january, _ = (checked_upload("co-andes", *andes(period=p), period=p) for p in (FEB, JAN, DEC))
    refused = ["Earlier periods are still open: 2026-12. Sign them off first."]
    assert screen(january)["refusals"] == refused
    response = sign(january, 1)
    assert (response.status_code, response.json()["detail"]) == (409, refused)
    with owner_connect() as conn:
        assert conn.execute("select count(*) from app.sign_offs where upload_id = %s", (january,)).fetchone() == (0,)
    assert screen(february)["refusals"] == ["Earlier periods are still open: 2026-12, 2027-01. Sign them off first."]
    # Another upload closes December, so the December upload that stays unsigned refuses nothing.
    assert signed_december(checked_upload, next_round, workbook_of)[1].status_code == 201
    assert screen(january)["refusals"] == [
        "The last approved cycle changed after the checks. Upload the file again as a new round."
    ]


def test_an_upload_of_a_closed_period_takes_no_new_round(checked_upload):
    data, file_format = payroll_file("co-andes", cycle_rows("co-andes", DEC), DEC)
    signed, other = (checked_upload("co-andes", data, file_format) for _ in range(2))
    assert sign(signed, 1).status_code == 201
    details = []
    for upload_id in (signed, other):
        response = api.post(f"/uploads/{upload_id}/rounds", headers=ANA, files={"file": (f"a.{file_format}", data)})
        assert response.status_code == 409
        details.append(response.json()["detail"])
    assert details == ["upload is signed_off", "the period 2026-12 is at or before the last approved cycle, 2026-12"]


def test_the_sign_off_screen_lists_what_stays_open(checked_upload, next_round, workbook_of):
    upload_id = checked_upload("co-andes", *andes())
    note = {"EMP0021": "New employee EMP0021.\nReason: hired on 1 December"}
    next_round("co-andes", upload_id, workbook_of(*andes(round_no=2), marker=f"{upload_id}:1", notes=note), "xlsx")
    view = screen(upload_id)
    assert (view["can_sign_off"], view["leavers"]) == (True, ["EMP0010"])
    assert {i["employee_id"] for i in view["open_warnings"]} == {"EMP0004", "EMP0021"}
    assert [(c["employee_id"], c["reason"]) for c in view["kept"]] == [("EMP0021", "hired on 1 December")]
    assert [(c["employee_id"], c["round"]) for c in view["outside"]] == [("EMP0004", 2)]


def test_effective_dates_and_this_cycle_amounts():
    baseline = baseline_from({NOV: [
        {"employee_id": "E1", "base_salary": "100", "bank_code": "10", "bonus": "5"},
        {"employee_id": "E3", "base_salary": "300", "bonus": "5"},
    ]})
    snapshot = read_snapshot(
        [["Id", "Salary", "Bonus", "From"], ["E1", "150", "", "15/12/2026"], ["E9", "90", "7", ""]],
        0, {"id": "employee_id", "salary": "base_salary", "bonus": "bonus", "from": "effective_date"}, {},
    )
    assert change_set(snapshot, baseline, [], DEC) == [
        {"type": "change", "employee_id": "E1", "field": "base_salary", "old": "100", "new": "150",
         "effective_date": "2026-12-15"},
        {"type": "payment", "employee_id": "E9", "field": "bonus", "amount": "7", "effective_date": "2026-12-01"},
        {"type": "joiner", "employee_id": "E9", "values": {"base_salary": "90"}, "effective_date": "2026-12-01"},
    ]
    # A bonus of November is never paid again, neither for E1 (empty cell) nor for E3 (not in the file). The effective
    # date belongs to this change-set only. A column that the file does not have keeps its last value.
    assert next_cycle(snapshot, baseline, []) == [
        {"employee_id": "E1", "base_salary": "150", "bank_code": "10"},
        {"employee_id": "E3", "base_salary": "300"},
        {"employee_id": "E9", "base_salary": "90", "bonus": "7"},
    ]


def test_a_payment_is_dated_in_the_period_whatever_the_date_of_the_row():
    # A full snapshot can repeat the date of an old change; that date must not move this month's bonus.
    baseline = baseline_from({NOV: [{"employee_id": "E1", "base_salary": "100"}]})
    snapshot = read_snapshot(
        [["Id", "Salary", "Bonus", "From"], ["E1", "150", "7", "01/03/2025"], ["E9", "90", "8", "15/12/2026"]],
        0, {"id": "employee_id", "salary": "base_salary", "bonus": "bonus", "from": "effective_date"}, {},
    )
    events = change_set(snapshot, baseline, [], DEC)
    assert [(e["type"], e["employee_id"], e["effective_date"]) for e in events] == [
        ("change", "E1", "2025-03-01"), ("payment", "E1", "2026-12-01"),
        ("payment", "E9", "2026-12-01"), ("joiner", "E9", "2026-12-15"),
    ]


@pytest.mark.parametrize("client_id", ["co-andes", "it-lumen"])
def test_the_signed_values_are_the_values_of_the_file(checked_upload, client_id):
    # CSV text and typed workbook cells, through the stored form and back as the baseline of January.
    rows = cycle_rows(client_id, DEC)
    upload_id = checked_upload(client_id, *payroll_file(client_id, rows, DEC))
    assert sign(upload_id, 1).status_code == 201
    events = api.get(f"/uploads/{upload_id}/change-set", headers=ANA).json()["events"]
    assert [(e["type"], e["employee_id"], e["field"], Decimal(e["amount"])) for e in events] == [
        ("payment", r["employee_id"], f, Decimal(r[f])) for r in rows for f in ("bonus", "overtime") if f in r
    ]
    with client_transaction(client_id) as conn:
        stored = baseline_from(approved_cycles(conn, client_cipher(conn, client_id), client_id, JAN))
    expected = baseline_from({DEC: rows})

    def values(baseline):
        return {i: {f: p.value for f, p in employee.items()} for i, employee in baseline.employees.items()}

    assert (stored.period, values(stored)) == (DEC, values(expected))


def test_sign_offs_of_one_client_run_one_at_a_time(checked_upload):
    # Review Focus 5: two uploads of one period.
    clean = payroll_file("co-andes", cycle_rows("co-andes", DEC), DEC)
    first, second = checked_upload("co-andes", *clean), checked_upload("co-andes", *clean)
    with ThreadPoolExecutor(1) as pool:
        with client_transaction("co-andes") as conn:
            sign_off(conn, "co-andes", first, 1, 1, "ana")
            waiting = pool.submit(sign, second, 1)
            for _ in range(200):
                if conn.execute("select 1 from pg_locks where locktype = 'advisory' and not granted").fetchone():
                    break
                time.sleep(0.05)
            else:
                pytest.fail("the second sign-off did not wait for the first")
        response = waiting.result()
    assert (response.status_code, response.json()["detail"]) == (
        409, ["The period 2026-12 is at or before the last approved cycle, 2026-12."],
    )
    with owner_connect() as conn:
        stored = conn.execute("select upload_id, change_set from app.sign_offs").fetchall()
        count = conn.execute("select count(*) from app.approved_cycle_rows where period = %s", (DEC,)).fetchone()[0]
    assert count == 20
    assert [upload_id for upload_id, _ in stored] == [first]
    assert b"events" not in bytes(stored[0][1])


def test_a_leaver_signed_in_december_does_not_leave_again_in_january(checked_upload, next_round, workbook_of):
    january = checked_upload("co-andes", *andes(period=JAN), period=JAN)  # against November: EMP0010 is missing
    signed_december(checked_upload, next_round, workbook_of)  # EMP0010 leaves in December
    next_round("co-andes", january, workbook_of(*andes(period=JAN), marker=f"{january}:1"), "xlsx")
    assert screen(january)["leavers"] == []
    assert sign(january, 2).status_code == 201
    events = api.get(f"/uploads/{january}/change-set", headers=ANA).json()["events"]
    assert {e["type"] for e in events} == {"payment"}


def test_a_remap_after_the_screen_refuses_the_sign_off(checked_upload):
    upload_id = checked_upload("co-andes", *payroll_file("co-andes", cycle_rows("co-andes", DEC), DEC))
    with client_transaction("co-andes") as conn:
        remap_round(conn, "co-andes", upload_id, 1, "ana", {"valor horas extra": "expenses"})
    # The screen names the version of the findings that it shows, so the user cannot sign findings they did not see.
    view = screen(upload_id)
    stale = "Mapping version 1 is not the latest. Read the sign-off screen again."
    assert (view["mapping_version"], view["refusals"]) == (1, ["The round is checking, not in review.", stale])
    check_round(upload_id, 1)
    assert sign(upload_id, 1, version=1).json()["detail"] == [stale]
    assert screen(upload_id)["mapping_version"] == 2
    assert sign(upload_id, 1, version=2).status_code == 201
    events = api.get(f"/uploads/{upload_id}/change-set", headers=ANA).json()["events"]
    assert {e["field"] for e in events} == {"bonus", "expenses"}  # read under version 2


def test_a_client_without_an_approved_cycle_cannot_sign_off(checked_upload):
    # Fails closed: nothing to compare with, so the change-set would be empty and the period would stay open.
    with owner_connect() as conn:
        conn.execute("delete from app.approved_cycle_rows where client_id = 'co-andes'")
    upload_id = checked_upload("co-andes", *payroll_file("co-andes", cycle_rows("co-andes", DEC), DEC))
    reasons = ["The client has no approved cycle to compare with."]
    view = screen(upload_id)
    assert (view["can_sign_off"], view["refusals"]) == (False, reasons)
    response = sign(upload_id, 1)
    assert (response.status_code, response.json()["detail"]) == (409, reasons)
    with owner_connect() as conn:
        assert conn.execute("select count(*) from app.sign_offs").fetchone() == (0,)


def test_a_round_without_findings_cannot_be_signed(checked_upload, next_round):
    upload_id = checked_upload("co-andes", *payroll_file("co-andes", cycle_rows("co-andes", DEC), DEC))
    next_round("co-andes", upload_id, b"not a workbook", "xlsx")
    view = screen(upload_id)
    assert (view["mapping_version"], view["can_sign_off"]) == (None, False)
    assert view["refusals"] == ["The round is unreadable, not in review."]
    assert sign(upload_id, 2).status_code == 409
    assert sign(upload_id, 9).status_code == 409  # there is no round 9
    change_set_response = api.get(f"/uploads/{upload_id}/change-set", headers=ANA)
    assert (change_set_response.status_code, change_set_response.json()) == (409, {"detail": "upload is unreadable"})
