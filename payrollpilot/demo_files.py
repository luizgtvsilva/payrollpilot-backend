"""Synthetic payroll files in each client's own format. Synthetic data only.

Run `python -m payrollpilot.demo_files OUT_DIR` to write the demo files: three co-andes cycles and two it-lumen cycles.
"""

import csv
import io
import sys
from datetime import date
from pathlib import Path

from openpyxl import Workbook

from payrollpilot.fields import FIELD_TYPES
from payrollpilot.seed import EMPLOYEES_PER_CLIENT, cycle_rows
from payrollpilot.synthetic import make_employees

ANDES_HEADERS = {
    "employee_id": "Código empleado", "first_name": "Nombres", "last_name": "Apellidos", "national_id": "Cédula",
    "start_date": "Fecha de ingreso", "base_salary": "Ret. mensual", "weekly_hours": "Horas semanales",
    "bank_code": "Banco", "bank_account_type": "Tipo de cuenta", "bank_account": "Número de cuenta",
    "bonus": "Bonificación", "overtime": "Valor horas extra",
}
RENAMED_ANDES_HEADERS = ANDES_HEADERS | {"base_salary": "Salario mensual"}
LUMEN_HEADERS = {
    "employee_id": "Matricola", "first_name": "Nome", "last_name": "Cognome", "national_id": "Codice fiscale",
    "start_date": "Data assunzione", "base_salary": "Retribuzione lorda", "weekly_hours": "Ore settimanali",
    "bank_account": "IBAN", "collective_agreement": "CCNL", "level": "Livello",
    "bonus": "Premio", "overtime": "Straordinari",
}
ITALIAN_MONTHS = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
                  "ottobre", "novembre", "dicembre"]


def payroll_file(
    client_id: str, rows: list[dict[str, str]], period: date, headers: dict[str, str] | None = None
) -> tuple[bytes, str]:
    """The client's file for the period, and its format ("csv" or "xlsx"). `headers` (field -> header) replaces the
    client's own headers, for the mapping test set."""
    if client_id == "co-andes":
        return _andes_csv(rows, headers or ANDES_HEADERS), "csv"
    if client_id == "it-lumen":
        return _lumen_workbook(rows, period, headers or LUMEN_HEADERS), "xlsx"
    raise LookupError(client_id)


def scenario_rows(period: date, round_no: int = 1) -> list[dict[str, str]]:
    """The co-andes demo of design 9.2. December round 1: EMP0003's salary x10, a new bank account for EMP0007,
    EMP0010 missing and the joiner EMP0021. Round 2 undoes the two mistakes and raises EMP0004's salary by 30%.
    January and February keep the standing values of round 2 with their own pay; February has EMP0005's salary x10."""
    joiner = make_employees("CO", EMPLOYEES_PER_CLIENT + 1, seed=0)[-1] | {"start_date": "2026-12-01"}
    rows = {r["employee_id"]: r for r in cycle_rows("co-andes", period) if r["employee_id"] != "EMP0010"}
    rows[joiner["employee_id"]] = joiner

    def salary(employee_id: str, factor: int, divisor: int = 1) -> None:
        row = rows[employee_id]
        rows[employee_id] = row | {"base_salary": str(int(row["base_salary"]) * factor // divisor)}

    if (period, round_no) == (date(2026, 12, 1), 1):
        salary("EMP0003", 10)
        rows["EMP0007"] = rows["EMP0007"] | {"bank_account": "1234567890"}
    else:
        salary("EMP0004", 13, 10)
    if period == date(2027, 2, 1):
        salary("EMP0005", 10)
    return list(rows.values())


def _andes_csv(rows: list[dict[str, str]], headers: dict[str, str]) -> bytes:
    # Semicolons, dates as DD/MM/YYYY, whole pesos; UTF-8 with BOM, as Excel writes it.
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\n")
    writer.writerow(headers.values())
    for row in rows:
        start = row.get("start_date", "")
        values = dict(row, start_date=date.fromisoformat(start).strftime("%d/%m/%Y") if start else "")
        writer.writerow(values.get(field, "") for field in headers)
    return out.getvalue().encode("utf-8-sig")


def _cell(field: str, text: str) -> object:
    """An empty value is an empty cell; dates and amounts are typed, as Excel stores them."""
    if not text:
        return None
    return {"date": date.fromisoformat, "money": float, "hours": int}.get(FIELD_TYPES[field], str)(text)


def _lumen_workbook(rows: list[dict[str, str]], period: date, headers: dict[str, str]) -> bytes:
    # A title row and an empty row above the headers; typed cells.
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Cedolini"
    sheet.append([f"Lumen Design S.r.l. - Cedolini {ITALIAN_MONTHS[period.month - 1]} {period.year}"])
    sheet.append([])
    sheet.append(list(headers.values()))
    for row in rows:
        sheet.append([_cell(field, row.get(field, "")) for field in headers])
    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()


if __name__ == "__main__":
    out_dir = Path(sys.argv[1])
    out_dir.mkdir(parents=True, exist_ok=True)
    december, january, february = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)
    files = {
        f"co-andes-{december:%Y-%m}.csv": payroll_file("co-andes", scenario_rows(december), december)[0],
        f"co-andes-{january:%Y-%m}.csv": payroll_file("co-andes", scenario_rows(january), january)[0],
        f"co-andes-{february:%Y-%m}.csv": payroll_file(
            "co-andes", scenario_rows(february), february, RENAMED_ANDES_HEADERS)[0],
    }
    for period in (december, january):
        files[f"it-lumen-{period:%Y-%m}.xlsx"] = payroll_file("it-lumen", cycle_rows("it-lumen", period), period)[0]
    for name, data in files.items():
        (out_dir / name).write_bytes(data)
