from datetime import date
from decimal import Decimal
from io import BytesIO
from statistics import median
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from payrollpilot.api import app
from payrollpilot.demo_files import payroll_file
from payrollpilot.db import owner_connect
from payrollpilot.fields import DESCRIPTIONS, NUMERIC_FIELDS
from payrollpilot.seed import BASELINE_PERIOD, cycle_rows, employees_of
from payrollpilot.tables import MAX_UPLOAD_BYTES

pytestmark = pytest.mark.usefixtures("fresh_db")
api = TestClient(app)
ANA = {"X-User-Id": "ana"}
BRUNO = {"X-User-Id": "bruno"}


def post_upload(client_id, data, filename, headers=ANA, period="2026-12", **form):
    return api.post(
        f"/clients/{client_id}/uploads", headers=headers, data={"period": period, **form},
        files={"file": (filename, data)},
    )


def demo(client_id, period=date(2026, 12, 1)):
    data, file_format = payroll_file(client_id, employees_of(client_id), period)
    return data, f"{client_id}.{file_format}"


def status(upload_id, headers=ANA):
    return api.get(f"/uploads/{upload_id}", headers=headers)


def confirm_proposals(upload_id):
    view = api.get(f"/uploads/{upload_id}/mapping", headers=ANA).json()
    decisions = {c["entry"]: c["target"] or "base_salary" for c in view["columns"] if c["needs_confirmation"]}
    return api.post(f"/uploads/{upload_id}/mapping/confirm", headers=ANA, json={"round": 1, "columns": decisions})


def test_upload_returns_202_and_the_status_follows_the_job():
    response = post_upload("it-lumen", *demo("it-lumen"))
    assert response.status_code == 202
    upload_id = response.json()["upload_id"]
    assert response.json()["status"] == "received"
    assert status(upload_id).json() == {
        "upload_id": upload_id, "client_id": "it-lumen", "period": "2026-12", "round": 1,
        "status": "awaiting_mapping", "tier": "new", "findings": None,
    }


def test_cycle_two_is_an_exact_match():
    first = post_upload("it-lumen", *demo("it-lumen")).json()["upload_id"]
    confirmed = confirm_proposals(first)
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "checking"
    second = post_upload("it-lumen", *demo("it-lumen", date(2027, 1, 1)), period="2027-01").json()["upload_id"]
    assert (status(second).json()["tier"], status(second).json()["status"]) == ("exact", "in_review")


def test_mapping_view_shows_proposals_and_targets():
    upload_id = post_upload("co-andes", *demo("co-andes")).json()["upload_id"]
    view = api.get(f"/uploads/{upload_id}/mapping", headers=ANA).json()
    assert view["tier"] == "new" and "ignore" in view["targets"]
    unknown = [c["header"] for c in view["columns"] if c["target"] is None]
    assert unknown == ["Ret. mensual"]


def test_invalid_confirmation_is_422_with_reasons():
    upload_id = post_upload("it-lumen", *demo("it-lumen")).json()["upload_id"]
    response = api.post(f"/uploads/{upload_id}/mapping/confirm", headers=ANA, json={"round": 1, "columns": {}})
    assert response.status_code == 422
    assert "no decision for column 'Retribuzione lorda'" in response.json()["detail"]


def test_second_confirmation_is_409():
    upload_id = post_upload("it-lumen", *demo("it-lumen")).json()["upload_id"]
    assert confirm_proposals(upload_id).status_code == 200
    assert confirm_proposals(upload_id).status_code == 409


def test_upload_rejects_bad_input():
    assert post_upload("it-lumen", b"x", "notes.txt").status_code == 415
    assert post_upload("it-lumen", b"x" * (MAX_UPLOAD_BYTES + 1), "big.csv").status_code == 413
    assert post_upload("it-lumen", b"a;b\n", "f.csv", period="2026-13").status_code == 422
    assert post_upload("it-lumen", b"not a zip", "f.xlsx").status_code == 422


def test_workbook_with_several_sheets_needs_a_sheet():
    wb = Workbook()
    wb.active.title = "Dicembre"
    wb.create_sheet("Note")
    out = BytesIO()
    wb.save(out)
    response = post_upload("it-lumen", out.getvalue(), "f.xlsx")
    assert response.status_code == 422 and response.json()["detail"] == "choose a sheet: Dicembre, Note"
    assert post_upload("it-lumen", out.getvalue(), "f.xlsx", sheet="Note").status_code == 202


def test_other_users_cannot_see_or_create_uploads():
    upload_id = post_upload("it-lumen", *demo("it-lumen")).json()["upload_id"]
    assert status(upload_id, BRUNO).status_code == 403
    assert status(uuid4()).status_code == 403
    assert post_upload("it-lumen", *demo("it-lumen"), headers=BRUNO).status_code == 403


def test_header_row_flow_through_the_api():
    upload_id = post_upload("co-andes", b"1;2;3\n4;5;6\n", "numbers.csv").json()["upload_id"]
    assert status(upload_id).json()["status"] == "awaiting_header_row"
    rows = api.get(f"/uploads/{upload_id}/first-rows", headers=ANA).json()
    assert rows == {"rows": [["1", "2", "3"], ["4", "5", "6"]]}
    chosen = api.post(f"/uploads/{upload_id}/header-row", headers=ANA, json={"round": 1, "header_row": 0})
    assert chosen.status_code == 202
    assert status(upload_id).json()["status"] == "awaiting_mapping"


def test_first_rows_of_an_unreadable_file_is_422():
    upload_id = post_upload("co-andes", b'a;b\n"' + b"x" * 200_000 + b"\n", "broken.csv").json()["upload_id"]
    assert status(upload_id).json()["status"] == "unreadable"
    response = api.get(f"/uploads/{upload_id}/first-rows", headers=ANA)
    assert response.status_code == 422
    assert response.json()["detail"].startswith("the file could not be read")


def test_mapping_view_shows_model_proposals_profiles_and_descriptions(model):
    model.answers = {"Ret. mensual": "base_salary"}
    upload_id = post_upload("co-andes", *demo("co-andes")).json()["upload_id"]
    view = api.get(f"/uploads/{upload_id}/mapping", headers=ANA).json()
    salary = next(c for c in view["columns"] if c["header"] == "Ret. mensual")
    assert (salary["target"], salary["source"], salary["reason"], salary["strong"]) == ("base_salary", "model", "fake", True)
    profile = salary["profile"]
    assert (profile["kind"], profile["format"], profile["length"]) == ("number", "whole numbers", [7, 7])
    assert view["targets"]["base_salary"] == DESCRIPTIONS["base_salary"]


def test_findings_view_groups_findings_with_messages():
    rows = cycle_rows("co-andes", date(2026, 12, 1))
    rows[2] = rows[2] | {"base_salary": str(int(rows[2]["base_salary"]) * 10)}
    data, file_format = payroll_file("co-andes", rows, date(2026, 12, 1))
    upload_id = post_upload("co-andes", data, f"co-andes.{file_format}").json()["upload_id"]
    assert confirm_proposals(upload_id).status_code == 200
    assert status(upload_id).json()["findings"] == {"blocking": 0, "awaiting_approval": 0, "warning": 2}
    view = api.get(f"/uploads/{upload_id}/findings", headers=ANA).json()
    assert {(g["check"], len(g["items"])) for g in view["groups"]} == {("change_above", 1), ("outside_history", 1)}
    assert all(g["items"][0]["message"].startswith("Ret. mensual ") for g in view["groups"])


def test_findings_before_the_checks_is_a_conflict():
    data, filename = demo("co-andes")
    upload_id = post_upload("co-andes", data, filename).json()["upload_id"]
    assert status(upload_id).json()["status"] == "awaiting_mapping"
    assert api.get(f"/uploads/{upload_id}/findings", headers=ANA).status_code == 409


def test_a_new_round_of_the_same_file_is_an_exact_match():
    upload_id = post_upload("it-lumen", *demo("it-lumen")).json()["upload_id"]
    confirm_proposals(upload_id)
    data, filename = demo("it-lumen")
    response = api.post(f"/uploads/{upload_id}/rounds", headers=ANA, files={"file": (filename, data)})
    assert (response.status_code, response.json()["round"]) == (202, 2)
    view = status(upload_id).json()
    assert (view["round"], view["tier"], view["status"]) == (2, "exact", "in_review")


def test_an_upload_for_an_approved_period_is_refused():
    for period in ("2026-11", "2026-10"):
        response = post_upload("it-lumen", *demo("it-lumen"), period=period)
        assert response.status_code == 409
        assert response.json()["detail"] == f"the period {period} is at or before the last approved cycle, 2026-11"


def test_a_new_round_needs_access_and_a_file_the_api_accepts():
    upload_id = post_upload("it-lumen", *demo("it-lumen")).json()["upload_id"]
    rounds = f"/uploads/{upload_id}/rounds"
    assert api.post(rounds, headers=BRUNO, files={"file": ("f.csv", b"a;b\n")}).status_code == 403
    assert api.post(rounds, headers=ANA, files={"file": ("f.pdf", b"x")}).status_code == 415


def remap(upload_id, columns, round_no=1):
    return api.post(f"/uploads/{upload_id}/mapping/remap", headers=ANA, json={"round": round_no, "columns": columns})


def test_remap_saves_the_next_version_and_checks_again(model):
    model.answers = {"Ret. mensual": "ignore"}
    upload_id = post_upload("co-andes", *demo("co-andes")).json()["upload_id"]
    confirm_proposals(upload_id)  # "Ret. mensual" -> ignore: Colombia needs a base_salary column
    checks = {g["check"] for g in api.get(f"/uploads/{upload_id}/findings", headers=ANA).json()["groups"]}
    assert "required_column" in checks
    response = remap(upload_id, {"ret mensual": "base_salary"})
    assert (response.status_code, response.json()["version"], response.json()["status"]) == (200, 2, "checking")
    findings = api.get(f"/uploads/{upload_id}/findings", headers=ANA).json()
    assert (findings["mapping_version"], findings["groups"]) == (2, [])
    assert api.get(f"/uploads/{upload_id}/mapping", headers=ANA).json()["confirmed"]["ret mensual"] == "base_salary"
    second = post_upload("co-andes", *demo("co-andes", date(2027, 1, 1)), period="2027-01").json()["upload_id"]
    assert status(second).json()["tier"] == "exact"
    assert api.get(f"/uploads/{second}/findings", headers=ANA).json()["mapping_version"] == 2


def test_remap_refusals():
    upload_id = post_upload("co-andes", *demo("co-andes")).json()["upload_id"]
    assert remap(upload_id, {"nombres": "ignore"}).status_code == 409  # awaiting_mapping
    confirm_proposals(upload_id)
    assert remap(upload_id, {"nope": "bonus"}).status_code == 422  # not a column of the file
    assert remap(upload_id, {"nombres": "last_name"}).status_code == 422  # used twice
    assert remap(upload_id, {"codigo empleado": "ignore"}).status_code == 422  # no employee_id
    assert remap(upload_id, {"nombres": "first_name"}).status_code == 422  # no change
    response = remap(upload_id, {"nombres": "ignore"}, round_no=2)
    assert (response.status_code, response.json()["detail"]) == (409, "round 2 is not the latest round")


SMALL = "Código empleado,Sueldo,Nombres\nEMP0001,1000,Ana\nEMP0002,2000,Luis\nEMP0003,9000,Marta\n".encode()


def post_small(data=SMALL):
    return api.post("/clients/co-andes/uploads", headers=ANA, data={"period": "2026-12"},
                    files={"file": ("small.csv", data)})


def mapping_view(upload_id):
    return api.get(f"/uploads/{upload_id}/mapping", headers=ANA).json()


def test_the_mapping_view_shows_the_history_and_the_column_numbers():
    view = mapping_view(post_small().json()["upload_id"])
    columns = {c["header"]: c for c in view["columns"]}
    assert columns["Sueldo"]["stats"] == {"count": 3, "median": "2000", "min": "1000", "max": "9000"}
    assert columns["Nombres"]["stats"] is None
    assert list(view["history"]) == list(NUMERIC_FIELDS)
    salary = view["history"]["base_salary"]
    assert [m["period"] for m in salary] == ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
    november = [Decimal(r["base_salary"]) for r in cycle_rows("co-andes", BASELINE_PERIOD)]
    assert salary[-1] == {"period": "2026-11", "count": 20, "median": format(median(november), "f"),
                          "min": format(min(november), "f"), "max": format(max(november), "f")}
    assert view["history"]["expenses"] == []


def test_without_approved_months_the_history_is_empty():
    with owner_connect() as conn:
        conn.execute("delete from app.approved_cycle_rows where client_id = 'co-andes'")
    view = mapping_view(post_small().json()["upload_id"])
    assert view["history"] == {field: [] for field in NUMERIC_FIELDS}


def test_a_later_round_shows_the_numbers_of_its_own_file():
    upload_id = post_small().json()["upload_id"]
    view = mapping_view(upload_id)
    columns = {c["entry"]: c["target"] or "base_salary" for c in view["columns"] if c["needs_confirmation"]}
    assert api.post(f"/uploads/{upload_id}/mapping/confirm", headers=ANA,
                    json={"round": 1, "columns": columns}).status_code == 200
    second = SMALL + "EMP0004,4000,Rosa\n".encode()
    assert api.post(f"/uploads/{upload_id}/rounds", headers=ANA,
                    files={"file": ("small.csv", second)}).status_code == 202
    view = mapping_view(upload_id)
    assert view["round"] == 2
    assert {c["header"]: c for c in view["columns"]}["Sueldo"]["stats"] == {
        "count": 4, "median": "3000", "min": "1000", "max": "9000"}
    assert len(view["history"]["base_salary"]) == 6
