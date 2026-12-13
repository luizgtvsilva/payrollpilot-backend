from datetime import date
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from payrollpilot.api import app
from payrollpilot.checking import check_round, round_findings
from payrollpilot.corrections import round_corrections
from payrollpilot.crypto import client_cipher
from payrollpilot.db import client_transaction, owner_connect
from payrollpilot.demo_files import RENAMED_ANDES_HEADERS, payroll_file, scenario_rows
from payrollpilot.seed import cycle_rows
from payrollpilot.uploads import add_round, confirm_mapping, latest_status, match_round, remap_round

pytestmark = pytest.mark.usefixtures("fresh_db")
api = TestClient(app)
ANA = {"X-User-Id": "ana"}
DEC = date(2026, 12, 1)
ROUND_TWO = {
    ("EMP0003", "base_salary", "change_above", "fixed", "scaled_power_of_10", None),
    ("EMP0004", "base_salary", "none", "fixed", "other", None),
    ("EMP0007", "bank_account", "critical_change", "fixed", "other", None),
    ("EMP0021", None, "new_joiner", "kept", None, None),
}


def andes(round_no=1, headers=None):
    return payroll_file("co-andes", scenario_rows(DEC, round_no), DEC, headers)


def stored(upload_id, round_no):
    with client_transaction("co-andes") as conn:
        found = round_findings(conn, "co-andes", upload_id, round_no)
        cipher = client_cipher(conn, "co-andes")
        return found, round_corrections(conn, cipher, upload_id, round_no, found.mapping_id, found.mapping_version)


def outcomes(corrections):
    return {(c.employee_id, c.field, c.check, c.outcome, c.fix_kind, c.reason) for c in corrections}


def test_round_two_of_the_copy_records_fixes_and_confirms_the_deleted_leaver(checked_upload, next_round, workbook_of):
    upload_id = checked_upload("co-andes", *andes())
    note = {"EMP0021": "New employee EMP0021.\nReason: hired on 1 December"}
    # Rows in reverse order: the compare is keyed by employee ID (Review Focus 1).
    edited = workbook_of(*andes(round_no=2), marker=f"{upload_id}:1", notes=note, reverse=True)
    next_round("co-andes", upload_id, edited, "xlsx")
    found, corrections = stored(upload_id, 2)
    assert outcomes(corrections) == ROUND_TWO - {("EMP0021", None, "new_joiner", "kept", None, None)} | {
        ("EMP0010", None, "possible_leaver", "removed", None, None),
        ("EMP0021", None, "new_joiner", "kept", None, "hired on 1 December"),
    }
    assert (found.possible_leavers, found.confirmed_leavers) == ([], ["EMP0010"])
    assert {(f.employee_id, f.check) for f in found.findings} == {("EMP0004", "change_above"), ("EMP0021", "new_joiner")}


def test_a_file_that_is_not_the_copy_leaves_the_leaver_open(checked_upload, next_round):
    upload_id = checked_upload("co-andes", *andes())
    next_round("co-andes", upload_id, *andes(round_no=2))
    found, corrections = stored(upload_id, 2)
    assert outcomes(corrections) == ROUND_TWO
    assert (found.possible_leavers, found.confirmed_leavers) == (["EMP0010"], [])
    assert ("EMP0010", "possible_leaver") in {(f.employee_id, f.check) for f in found.findings}


def test_a_broken_id_column_confirms_no_leaver(checked_upload, next_round, workbook_of):
    upload_id = checked_upload("co-andes", *andes())
    no_ids = payroll_file("co-andes", [r | {"employee_id": ""} for r in scenario_rows(DEC)], DEC)
    next_round("co-andes", upload_id, workbook_of(*no_ids, marker=f"{upload_id}:1"), "xlsx")
    found, corrections = stored(upload_id, 2)
    assert found.confirmed_leavers == []
    assert ("EMP0010", "removed") not in {(c.employee_id, c.outcome) for c in corrections}
    next_round("co-andes", upload_id, *andes(round_no=2))
    found, _ = stored(upload_id, 3)
    assert (found.possible_leavers, found.confirmed_leavers) == (["EMP0010"], [])


def copy_with_id(upload_id, old, new):
    """The real copy as the user saves it, with the employee ID `old` changed to `new`. A row that has `new` already
    (the copy adds a possible leaver back) is deleted: the person keeps one row."""
    workbook = load_workbook(BytesIO(api.get(f"/uploads/{upload_id}/review-copy", headers=ANA).content))
    sheet = workbook.active
    rows = {sheet.cell(r, 1).value: r for r in range(2, sheet.max_row + 1)}
    sheet.cell(rows[old], 1).value = new
    if new in rows:
        sheet.delete_rows(rows[new])
    out = BytesIO()
    workbook.save(out)
    return out.getvalue()


def blocking(found):
    return [(f.employee_id, f.check) for f in found.findings if f.severity == "blocking"]


def test_a_kept_leaver_row_with_a_mistyped_id_is_a_clash_and_not_a_leaver(checked_upload, next_round):
    rows = [r for r in cycle_rows("co-andes", DEC) if r["employee_id"] != "EMP0010"]
    upload_id = checked_upload("co-andes", *payroll_file("co-andes", rows, DEC))
    next_round("co-andes", upload_id, copy_with_id(upload_id, "EMP0010", "EMP0110"), "xlsx")
    signed = api.post(f"/uploads/{upload_id}/sign-off", headers=ANA, json={"round": 2, "mapping_version": 1})
    assert (signed.status_code, signed.json()) == (409, {"detail": ["Blocking findings are open: 1."]})
    found, corrections = stored(upload_id, 2)
    assert (blocking(found), found.confirmed_leavers) == ([("EMP0110", "joiner_id_clash")], [])
    assert corrections == []  # nobody removed the row of EMP0010
    next_round("co-andes", upload_id, copy_with_id(upload_id, "EMP0110", "EMP0010"), "xlsx")
    found, _ = stored(upload_id, 3)
    assert (found.findings, found.possible_leavers, found.confirmed_leavers) == ([], [], [])


def test_an_earlier_confirmation_ends_when_a_new_id_has_the_national_id(checked_upload, next_round, workbook_of):
    everyone = cycle_rows("co-andes", DEC)
    without = payroll_file("co-andes", [r for r in everyone if r["employee_id"] != "EMP0010"], DEC)
    upload_id = checked_upload("co-andes", *without)
    next_round("co-andes", upload_id, workbook_of(*without, marker=f"{upload_id}:1"), "xlsx")
    assert stored(upload_id, 2)[0].confirmed_leavers == ["EMP0010"]
    mistyped = [r | {"employee_id": "EMP0110"} if r["employee_id"] == "EMP0010" else r for r in everyone]
    next_round("co-andes", upload_id, *payroll_file("co-andes", mistyped, DEC))
    found, _ = stored(upload_id, 3)
    assert (blocking(found), found.confirmed_leavers) == ([("EMP0110", "joiner_id_clash")], [])


def test_a_repeated_job_stores_one_set_and_a_remap_stores_the_next(checked_upload, next_round):
    upload_id = checked_upload("co-andes", *andes())
    next_round("co-andes", upload_id, *andes(round_no=2))
    check_round(upload_id, 2)

    def rows():
        with owner_connect() as conn:
            return conn.execute("select count(*) from app.corrections where upload_id = %s", (upload_id,)).fetchone()[0]

    assert rows() == 4
    with client_transaction("co-andes") as conn:
        remap_round(conn, "co-andes", upload_id, 2, "ana", {"valor horas extra": "expenses"})
    check_round(upload_id, 2)
    found, corrections = stored(upload_id, 2)
    assert (rows(), found.mapping_version, outcomes(corrections)) == (8, 2, ROUND_TWO)


def test_an_unreadable_round_is_skipped_by_the_compare(checked_upload, next_round):
    upload_id = checked_upload("co-andes", *andes())
    next_round("co-andes", upload_id, b"not a workbook", "xlsx")  # round 2 ends unreadable
    next_round("co-andes", upload_id, *andes(round_no=2))
    assert outcomes(stored(upload_id, 3)[1]) == ROUND_TWO


def test_a_renamed_header_in_round_two_is_mapped_then_compared_by_field(checked_upload, model):
    # Review Focus 4.
    model.answers = {"Salario mensual": "base_salary"}
    upload_id = checked_upload("co-andes", *andes())
    data, file_format = andes(round_no=2, headers=RENAMED_ANDES_HEADERS)
    with client_transaction("co-andes") as conn:
        add_round(conn, "co-andes", upload_id, "ana", file_format, None, data)
    match_round(upload_id, 2)
    with client_transaction("co-andes") as conn:
        assert latest_status(conn, upload_id, 2) == "awaiting_mapping"
        confirm_mapping(conn, "co-andes", upload_id, 2, "ana", {"salario mensual": "base_salary"})
    check_round(upload_id, 2)
    assert outcomes(stored(upload_id, 2)[1]) == ROUND_TWO


def test_the_corrections_view_names_the_header(checked_upload, next_round):
    upload_id = checked_upload("co-andes", *andes())
    assert api.get(f"/uploads/{upload_id}/corrections", headers=ANA).json()["items"] == []
    next_round("co-andes", upload_id, *andes(round_no=2))
    view = api.get(f"/uploads/{upload_id}/corrections", headers=ANA).json()
    item = next(i for i in view["items"] if i["employee_id"] == "EMP0003")
    salary = next(r for r in cycle_rows("co-andes", DEC) if r["employee_id"] == "EMP0003")["base_salary"]
    assert (view["round"], item["header"], item["original"], item["new"]) == (
        2, "Ret. mensual", str(int(salary) * 10), salary,
    )


def test_the_previous_round_is_read_under_the_mapping_of_its_findings(checked_upload, model):
    # Round 1 is re-mapped but not checked again: it keeps its version 1 findings, so the compare must read its cells
    # under version 1. Round 2 has the renamed header, so it is not an exact match of version 2 and keeps base_salary.
    model.answers = {"Salario mensual": "base_salary"}
    upload_id = checked_upload("co-andes", *andes())
    with client_transaction("co-andes") as conn:
        remap_round(conn, "co-andes", upload_id, 1, "ana", {"ret mensual": "ignore"})
    data, file_format = andes(round_no=2, headers=RENAMED_ANDES_HEADERS)
    with client_transaction("co-andes") as conn:
        add_round(conn, "co-andes", upload_id, "ana", file_format, None, data)
    match_round(upload_id, 2)
    with client_transaction("co-andes") as conn:
        assert latest_status(conn, upload_id, 1) == "checking"
        confirm_mapping(conn, "co-andes", upload_id, 2, "ana", {"salario mensual": "base_salary"})
    check_round(upload_id, 2)
    assert outcomes(stored(upload_id, 2)[1]) == ROUND_TWO


def test_a_workbook_that_is_not_the_copy_is_not_read_for_notes(checked_upload, next_round, workbook_of, monkeypatch):
    # Reasons live only in the copy's notes, so a client's own workbook is never loaded in full mode.
    def full_load(*args):
        raise AssertionError("read_notes on a workbook that is not the copy")

    monkeypatch.setattr("payrollpilot.checking.read_notes", full_load)
    upload_id = checked_upload("co-andes", *andes())
    next_round("co-andes", upload_id, workbook_of(*andes(round_no=2)), "xlsx")
    with client_transaction("co-andes") as conn:
        assert latest_status(conn, upload_id, 2) == "in_review"
    assert outcomes(stored(upload_id, 2)[1]) == ROUND_TWO


JAN = date(2027, 1, 1)


def salary_of(employee_id):
    return int(next(r for r in cycle_rows("co-andes", DEC) if r["employee_id"] == employee_id)["base_salary"])


def times_ten(rows, employee_id):
    return [r | {"base_salary": str(int(r["base_salary"]) * 10)} if r["employee_id"] == employee_id else r
            for r in rows]


def test_a_december_fix_is_suggested_in_january(checked_upload, next_round):
    upload_id = checked_upload("co-andes", *andes())
    next_round("co-andes", upload_id, *andes(round_no=2))
    january = checked_upload("co-andes", *payroll_file("co-andes", times_ten(scenario_rows(JAN), "EMP0005"), JAN),
                             period=JAN)
    with client_transaction("co-andes") as conn:
        found = {(f.employee_id, f.check): f for f in round_findings(conn, "co-andes", january, 1).findings}
    assert found[("EMP0005", "change_above")].suggestion == {
        "kind": "scaled_power_of_10", "period": "2026-12-01", "detail": "0.1", "value": f"{salary_of('EMP0005'):,}",
    }
    assert found[("EMP0005", "outside_history")].suggestion is None  # the correction carries change_above (R5)
    view = api.get(f"/uploads/{january}/findings", headers=ANA).json()
    items = {(i["employee_id"], g["check"]): i for g in view["groups"] for i in g["items"]}
    assert items[("EMP0005", "change_above")]["suggestion"] == (
        f"Same as December 2026: the value was 10 times too large. Suggested value: {salary_of('EMP0005'):,}."
    )


def test_a_fix_in_this_round_is_suggested_for_the_same_mistake_elsewhere(checked_upload, next_round):
    upload_id = checked_upload("co-andes", *andes())
    assert all(f.suggestion is None for f in stored(upload_id, 1)[0].findings)
    next_round("co-andes", upload_id, *payroll_file("co-andes", times_ten(scenario_rows(DEC, 2), "EMP0005"), DEC))
    found = {(f.employee_id, f.check): f for f in stored(upload_id, 2)[0].findings}
    assert found[("EMP0005", "change_above")].suggestion["kind"] == "scaled_power_of_10"
