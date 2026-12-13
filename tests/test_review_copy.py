# tests/test_review_copy.py
import zipfile
from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from payrollpilot.api import app
from payrollpilot.checking import round_findings
from payrollpilot.corrections import round_corrections
from payrollpilot.crypto import client_cipher
from payrollpilot.db import client_transaction
from payrollpilot.demo_files import payroll_file, scenario_rows
from payrollpilot.messages import CELL_END, COLUMN_END, LEAVER_END
from payrollpilot.review_copy import NOTE_AUTHOR
from payrollpilot.seed import BASELINE_PERIOD, cycle_rows
from payrollpilot.tables import copy_marker, read_rows

pytestmark = pytest.mark.usefixtures("fresh_db")
api = TestClient(app)
ANA = {"X-User-Id": "ana"}
DEC = date(2026, 12, 1)
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def andes(round_no=1):
    return payroll_file("co-andes", scenario_rows(DEC, round_no), DEC)


def copy_of(upload_id):
    response = api.get(f"/uploads/{upload_id}/review-copy", headers=ANA)
    assert response.status_code == 200
    return response


def sheet_of(response):
    return load_workbook(BytesIO(response.content)).active


def row_of(sheet, employee_id):
    return next(r for r in range(1, sheet.max_row + 1) if sheet.cell(r, 1).value == employee_id)


def cells(rows):
    """Empty text is an empty cell, and trailing empty cells do not count."""
    result = []
    for row in rows:
        row = [None if cell == "" else cell for cell in row]
        while row and row[-1] is None:
            row.pop()
        result.append(row)
    return result


def test_a_flagged_cell_gets_a_fill_and_one_note(checked_upload):
    upload_id = checked_upload("co-andes", *andes())
    response = copy_of(upload_id)
    assert response.headers["content-type"] == XLSX
    assert response.headers["content-disposition"] == 'attachment; filename="co-andes-2026-12-round-1.xlsx"'
    sheet = sheet_of(response)
    salary = sheet.cell(row_of(sheet, "EMP0003"), 6)  # "Ret. mensual" is the sixth column
    groups = api.get(f"/uploads/{upload_id}/findings", headers=ANA).json()["groups"]
    texts = {g["check"]: i["message"] for g in groups for i in g["items"] if i["employee_id"] == "EMP0003"}
    assert salary.fill.fgColor.rgb == "00FFEB9C"
    assert salary.comment.author == NOTE_AUTHOR
    assert salary.comment.text == (
        f"{texts['change_above']}\n\n{texts['outside_history']}\n\n{CELL_END}\nReason: "
    )


def test_the_copy_of_a_csv_has_the_same_cells_and_carries_the_marker(checked_upload):
    data, file_format = andes()
    upload_id = checked_upload("co-andes", data, file_format)
    copy = copy_of(upload_id).content
    original = cells(read_rows(data, file_format, None))
    assert cells(read_rows(copy, "xlsx", None))[: len(original)] == original
    assert load_workbook(BytesIO(copy)).sheetnames == ["Review"]
    assert copy_marker(copy) == f"{upload_id}:1"


def test_a_leaver_comes_back_in_italics_without_this_cycle_amounts(checked_upload):
    upload_id = checked_upload("co-andes", *andes())
    sheet = sheet_of(copy_of(upload_id))
    last = sheet.max_row
    november = next(r for r in cycle_rows("co-andes", BASELINE_PERIOD) if r["employee_id"] == "EMP0010")
    values = [cell.value for cell in sheet[last]]
    assert (values[0], values[5], values[10:]) == ("EMP0010", int(november["base_salary"]), [None, None])
    assert all(cell.font.i for cell in sheet[last] if cell.value is not None)
    assert sheet.cell(last, 1).comment.text == (
        f"Employee EMP0010 is not in the file. Did this person leave?\n\n{LEAVER_END}\nReason: "
    )
    header = sheet.cell(1, 1)
    assert header.comment is None and header.fill.fill_type is None  # the added row has the note


def test_a_column_issue_notes_the_header_and_fills_the_column(checked_upload):
    rows = [r | {"national_id": "12AB"} for r in cycle_rows("co-andes", DEC)]
    upload_id = checked_upload("co-andes", *payroll_file("co-andes", rows, DEC))
    sheet = sheet_of(copy_of(upload_id))
    header = sheet.cell(1, 4)  # "Cédula"
    assert header.fill.fgColor.rgb == "00FFC7CE"
    assert header.comment.text.endswith(COLUMN_END)
    assert all(sheet.cell(r, 4).fill.fgColor.rgb == "00FFC7CE" and sheet.cell(r, 4).comment is None
               for r in range(2, 22))


def test_a_cell_that_looks_like_a_formula_stays_text(checked_upload):
    rows = cycle_rows("co-andes", DEC)
    rows[0] = rows[0] | {"first_name": '=HYPERLINK("http://example.invalid","x")'}
    upload_id = checked_upload("co-andes", *payroll_file("co-andes", rows, DEC))
    copy = copy_of(upload_id).content
    assert b"<f>" not in zipfile.ZipFile(BytesIO(copy)).read("xl/worksheets/sheet1.xml")


@pytest.mark.parametrize("client_id", ["co-andes", "it-lumen"])
def test_the_untouched_copy_uploaded_again_changes_nothing(checked_upload, next_round, client_id):
    # Review Focus 2.
    rows = cycle_rows(client_id, DEC)
    rows[2] = rows[2] | {"base_salary": str(Decimal(rows[2]["base_salary"]) * 10)}
    del rows[9]
    upload_id = checked_upload(client_id, *payroll_file(client_id, rows, DEC))
    next_round(client_id, upload_id, copy_of(upload_id).content, "xlsx")
    with client_transaction(client_id) as conn:
        before = round_findings(conn, client_id, upload_id, 1)
        after = round_findings(conn, client_id, upload_id, 2)
        corrections = round_corrections(conn, client_cipher(conn, client_id), upload_id, 2, after.mapping_id,
                                        after.mapping_version)

    def key(finding):
        return finding.employee_id, finding.check, finding.field

    assert {key(f) for f in after.findings} == {key(f) for f in before.findings if f.check != "possible_leaver"}
    assert {c.outcome for c in corrections} == {"kept"}
    assert (after.possible_leavers, after.confirmed_leavers) == ([], [])


def test_the_note_of_a_kept_value_repeats_its_reason(checked_upload, next_round, workbook_of):
    upload_id = checked_upload("co-andes", *andes())
    note = {"EMP0021": "New employee EMP0021.\nReason: hired on 1 December"}
    next_round("co-andes", upload_id, workbook_of(*andes(round_no=2), marker=f"{upload_id}:1", notes=note), "xlsx")
    sheet = sheet_of(copy_of(upload_id))
    assert sheet.cell(row_of(sheet, "EMP0021"), 1).comment.text.endswith("\nReason: hired on 1 December")


def test_no_copy_before_the_checks():
    data, file_format = andes()
    response = api.post("/clients/co-andes/uploads", headers=ANA, data={"period": "2026-12"},
                        files={"file": (f"andes.{file_format}", data)})
    upload_id = response.json()["upload_id"]  # a new client file waits for its mapping
    assert api.get(f"/uploads/{upload_id}/review-copy", headers=ANA).status_code == 409


def test_a_control_character_in_a_cell_does_not_stop_the_copy(checked_upload, next_round):
    rows = cycle_rows("co-andes", DEC)
    rows[0] = rows[0] | {"first_name": "a\x01b"}
    upload_id = checked_upload("co-andes", *payroll_file("co-andes", rows, DEC))
    next_round("co-andes", upload_id, copy_of(upload_id).content, "xlsx")
    with client_transaction("co-andes") as conn:
        found = round_findings(conn, "co-andes", upload_id, 2)
        corrections = round_corrections(conn, client_cipher(conn, "co-andes"), upload_id, 2, found.mapping_id,
                                        found.mapping_version)
    assert [c for c in corrections if c.check == "none"] == []
