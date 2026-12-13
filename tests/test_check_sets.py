from datetime import date

import pytest

from payrollpilot.checking import round_findings
from payrollpilot.db import client_transaction
from payrollpilot.demo_files import payroll_file
from payrollpilot.seed import cycle_rows
from payrollpilot.synthetic import make_employees

pytestmark = pytest.mark.usefixtures("fresh_db")
DEC = date(2026, 12, 1)


def found(checked_upload, client_id, data, file_format):
    upload_id = checked_upload(client_id, data, file_format)
    with client_transaction(client_id) as conn:
        return {(f.employee_id, f.check, f.severity) for f in round_findings(conn, client_id, upload_id, 1).findings}


def by_id(rows):
    return {r["employee_id"]: r for r in rows}


def test_colombia(checked_upload):
    rows = cycle_rows("co-andes", DEC)
    e = by_id(rows)
    fresh = make_employees("CO", 2, seed=99)
    assert not {f["national_id"] for f in fresh} & {r["national_id"] for r in rows}
    e["EMP0003"]["base_salary"] = str(int(e["EMP0003"]["base_salary"]) * 10)
    e["EMP0004"]["base_salary"] = "1000000"
    e["EMP0005"]["national_id"] = "12AB"
    e["EMP0006"]["bank_account"] = "12-34"
    e["EMP0007"]["bank_account"] = "12345678901"
    joiners = [
        e["EMP0001"] | {"employee_id": "EMP0097", "national_id": fresh[0]["national_id"], "start_date": ""},
        e["EMP0001"] | {"employee_id": "EMP0098", "national_id": fresh[1]["national_id"], "start_date": "2026-12-01"},
        e["EMP0001"] | {"employee_id": "EMP0099", "national_id": e["EMP0002"]["national_id"]},
    ]
    rows = [r for r in rows if r["employee_id"] != "EMP0010"] + [e["EMP0008"]] + joiners
    data, file_format = payroll_file("co-andes", rows, DEC)
    # A date that does not exist, written into the CSV text: payroll_file only writes real dates.
    old = date.fromisoformat(e["EMP0011"]["start_date"]).strftime("%d/%m/%Y")
    text = "\n".join(line.replace(old, "31/02/2020") if line.startswith("EMP0011;") else line
                     for line in data.decode("utf-8-sig").split("\n"))
    assert found(checked_upload, "co-andes", text.encode("utf-8-sig"), file_format) == {
        ("EMP0003", "outside_history", "warning"), ("EMP0003", "change_above", "warning"),
        ("EMP0004", "below_minimum", "warning"), ("EMP0004", "change_above", "warning"),
        ("EMP0004", "outside_history", "warning"),
        ("EMP0005", "invalid_national_id", "blocking"),
        ("EMP0006", "invalid_bank_account", "blocking"),
        ("EMP0007", "critical_change", "awaiting_approval"),
        ("EMP0008", "duplicate_row", "blocking"),
        ("EMP0010", "possible_leaver", "warning"),
        ("EMP0011", "type_format", "blocking"),
        ("EMP0097", "joiner_incomplete", "blocking"),
        ("EMP0098", "new_joiner", "warning"),
        ("EMP0099", "joiner_id_clash", "blocking"),
    }


def test_italy(checked_upload):
    rows = cycle_rows("it-lumen", DEC)
    e = by_id(rows)
    fresh = make_employees("IT", 3, seed=99)
    assert not {f["national_id"] for f in fresh} & {r["national_id"] for r in rows}
    cf = e["M00003"]["national_id"]
    e["M00003"]["national_id"] = cf[:15] + chr((ord(cf[15]) - 65 + 1) % 26 + 65)
    e["M00004"]["bank_account"] = e["M00004"]["bank_account"][:2] + "00" + e["M00004"]["bank_account"][4:]
    e["M00005"]["base_salary"] = f"{float(e['M00005']['base_salary']) * 100:.2f}"
    e["M00006"]["bank_account"] = fresh[2]["bank_account"]
    joiners = [
        e["M00001"] | {"employee_id": "M00097", "national_id": fresh[0]["national_id"], "level": ""},
        e["M00001"] | {"employee_id": "M00098", "national_id": fresh[1]["national_id"],
                       "collective_agreement": "CCNL Commercio", "level": "4", "base_salary": "1000.00"},
    ]
    rows = [r for r in rows if r["employee_id"] != "M00010"] + [e["M00008"]] + joiners
    assert found(checked_upload, "it-lumen", *payroll_file("it-lumen", rows, DEC)) == {
        ("M00003", "invalid_national_id", "blocking"),
        ("M00004", "invalid_bank_account", "blocking"),
        ("M00005", "outside_history", "warning"), ("M00005", "change_above", "warning"),
        ("M00006", "critical_change", "awaiting_approval"),
        ("M00008", "duplicate_row", "blocking"),
        ("M00010", "possible_leaver", "warning"),
        ("M00097", "joiner_incomplete", "blocking"),
        ("M00098", "new_joiner", "warning"), ("M00098", "below_minimum", "warning"),
        ("M00098", "outside_history", "warning"),
    }


def test_merged_csv_rows_show_as_possible_leavers(checked_upload):
    # Review Focus 3 (plan 2 carry): two stray quotes merge the rows EMP0005–EMP0009 into one row. The csv module
    # reads them so (checked on the plan 3 code). No employee is lost without a finding.
    data, file_format = payroll_file("co-andes", cycle_rows("co-andes", DEC), DEC)
    data = data.replace(b"\nEMP0005;", b'\nEMP0005;"', 1).replace(b"\nEMP0009;", b'\nEMP0009;"', 1)
    upload_id = checked_upload("co-andes", data, file_format)
    with client_transaction("co-andes") as conn:
        leavers = {f.employee_id for f in round_findings(conn, "co-andes", upload_id, 1).findings
                   if f.check == "possible_leaver"}
    assert leavers == {"EMP0006", "EMP0007", "EMP0008", "EMP0009"}  # 4 of 20: not above 20%, so row findings
