from datetime import date
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from payrollpilot.api import app
from payrollpilot.demo_files import payroll_file
from payrollpilot.fields import DESCRIPTIONS
from payrollpilot.seed import cycle_rows, employees_of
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
