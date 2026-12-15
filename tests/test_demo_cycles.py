# tests/test_demo_cycles.py
"""Design 9.2, steps 1 and 3, through the API: three cycles of co-andes with the Excel round trip."""
from datetime import date
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from openpyxl.comments import Comment

from payrollpilot.api import app
from payrollpilot.db import client_transaction
from payrollpilot.demo_files import ANDES_HEADERS, RENAMED_ANDES_HEADERS, payroll_file, scenario_rows
from payrollpilot.seed import cycle_rows

pytestmark = pytest.mark.usefixtures("fresh_db")
api = TestClient(app)
ANA = {"X-User-Id": "ana"}
DEC, JAN, FEB = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)


def upload(period, headers=ANDES_HEADERS):
    data, _ = payroll_file("co-andes", scenario_rows(period), period, headers)
    response = api.post("/clients/co-andes/uploads", headers=ANA, data={"period": f"{period:%Y-%m}"},
                        files={"file": ("andes.csv", data)})
    assert response.status_code == 202
    return response.json()["upload_id"]


def confirm(upload_id):
    view = api.get(f"/uploads/{upload_id}/mapping", headers=ANA).json()
    columns = {c["entry"]: c["target"] for c in view["columns"] if c["needs_confirmation"]}
    response = api.post(f"/uploads/{upload_id}/mapping/confirm", headers=ANA,
                        json={"round": view["round"], "columns": columns})
    assert response.status_code == 200


def findings(upload_id):
    groups = api.get(f"/uploads/{upload_id}/findings", headers=ANA).json()["groups"]
    return {(i["employee_id"], g["check"]): i for g in groups for i in g["items"]}


def edit_copy(upload_id, values, delete, reasons):
    """What the user does in Excel: edit cells, delete rows and write reasons in the notes."""
    workbook = load_workbook(BytesIO(api.get(f"/uploads/{upload_id}/review-copy", headers=ANA).content))
    sheet = workbook.active
    columns = {cell.value: cell.column for cell in sheet[1]}
    rows = {sheet.cell(r, 1).value: r for r in range(2, sheet.max_row + 1)}
    for employee_id, cells in values.items():
        for field, value in cells.items():
            sheet.cell(rows[employee_id], columns[ANDES_HEADERS[field]]).value = value
    for employee_id, reason in reasons.items():
        cell = sheet.cell(rows[employee_id], 1)
        cell.comment = Comment(cell.comment.text + reason, cell.comment.author)
    for employee_id in sorted(delete, key=rows.get, reverse=True):
        sheet.delete_rows(rows[employee_id])
    out = BytesIO()
    workbook.save(out)
    return out.getvalue()


def sign_off(upload_id):
    screen = api.get(f"/uploads/{upload_id}/sign-off", headers=ANA).json()
    response = api.post(f"/uploads/{upload_id}/sign-off", headers=ANA,
                        json={"round": screen["round"], "mapping_version": screen["mapping_version"]})
    return screen, response


def test_three_cycles_of_the_demo(model):
    model.answers = {"Ret. mensual": "base_salary", "Salario mensual": "base_salary"}
    december = {r["employee_id"]: r for r in cycle_rows("co-andes", DEC)}

    # Cycle 1, round 1: a new file. The model maps "Ret. mensual", and the checks flag the inserted mistakes.
    first = upload(DEC)
    confirm(first)
    assert set(findings(first)) == {
        ("EMP0003", "change_above"), ("EMP0003", "outside_history"), ("EMP0007", "critical_change"),
        ("EMP0010", "possible_leaver"), ("EMP0021", "new_joiner"),
    }
    screen, refused = sign_off(first)
    assert (refused.status_code, screen["refusals"]) == (409, ["Critical changes wait for a second approval: 1."])

    # Round 2: fix, keep with a reason, delete the leaver row, undo the critical change, and one new edit.
    salary = int(december["EMP0004"]["base_salary"]) * 13 // 10
    edited = edit_copy(
        first,
        values={"EMP0003": {"base_salary": december["EMP0003"]["base_salary"]},
                "EMP0007": {"bank_account": december["EMP0007"]["bank_account"]},
                "EMP0004": {"base_salary": str(salary)}},
        delete=["EMP0010"], reasons={"EMP0021": "hired on 1 December"},
    )
    response = api.post(f"/uploads/{first}/rounds", headers=ANA, files={"file": ("andes.xlsx", edited)})
    assert response.status_code == 202
    assert set(findings(first)) == {("EMP0004", "change_above"), ("EMP0021", "new_joiner")}
    items = api.get(f"/uploads/{first}/corrections", headers=ANA).json()["items"]
    assert {(c["employee_id"], c["check"], c["outcome"], c["fix_kind"], c["reason"]) for c in items} == {
        ("EMP0003", "change_above", "fixed", "scaled_power_of_10", None),
        ("EMP0004", "none", "fixed", "other", None),
        ("EMP0007", "critical_change", "fixed", "other", None),
        ("EMP0010", "possible_leaver", "removed", None, None),
        ("EMP0021", "new_joiner", "kept", None, "hired on 1 December"),
    }
    screen, signed = sign_off(first)
    assert (signed.status_code, screen["round"], screen["refusals"], screen["leavers"]) == (201, 2, [], ["EMP0010"])
    assert [c["employee_id"] for c in screen["kept"]] == ["EMP0021"]
    assert [c["employee_id"] for c in screen["outside"]] == ["EMP0004"]
    events = api.get(f"/uploads/{first}/change-set", headers=ANA).json()["events"]
    assert {(e["type"], e["employee_id"]) for e in events if e["type"] != "payment"} == {
        ("change", "EMP0004"), ("joiner", "EMP0021"), ("leaver", "EMP0010"),
    }

    # Cycle 2: the same shape is an exact match, against the signed December.
    second = upload(JAN)
    assert api.get(f"/uploads/{second}", headers=ANA).json()["tier"] == "exact"
    assert findings(second) == {}
    assert sign_off(second)[1].status_code == 201

    # Cycle 3: a renamed header (close match) and a repeated mistake. The December fix comes back.
    third = upload(FEB, RENAMED_ANDES_HEADERS)
    salary = api.get(f"/uploads/{third}/mapping", headers=ANA).json()["history"]["base_salary"]
    assert [m["period"] for m in salary][-2:] == ["2026-12", "2027-01"]
    with client_transaction("co-andes") as conn:
        january = conn.execute(
            "select count(*) from app.approved_cycle_rows where period = %s", (JAN,)).fetchone()[0]
    assert salary[-1]["count"] == january
    assert api.get(f"/uploads/{third}", headers=ANA).json()["tier"] == "close"
    confirm(third)
    found = findings(third)
    assert set(found) == {("EMP0005", "change_above"), ("EMP0005", "outside_history")}
    assert found[("EMP0005", "change_above")]["suggestion"] == (
        "Same as December 2026: the value was 10 times too large. "
        f"Suggested value: {int(december['EMP0005']['base_salary']):,}."
    )
    assert found[("EMP0005", "outside_history")]["suggestion"] is None
