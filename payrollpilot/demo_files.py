"""Synthetic payroll files in each client's own format. Synthetic data only.

Run `python -m payrollpilot.demo_files OUT_DIR` to write the demo files for both clients and both periods.
"""

import csv
import io
import sys
from datetime import date
from pathlib import Path

from openpyxl import Workbook

from payrollpilot.fields import FIELD_TYPES
from payrollpilot.seed import CLIENTS, cycle_rows

ANDES_HEADERS = {
    "employee_id": "Código empleado", "first_name": "Nombres", "last_name": "Apellidos", "national_id": "Cédula",
    "start_date": "Fecha de ingreso", "base_salary": "Ret. mensual", "weekly_hours": "Horas semanales",
    "bank_code": "Banco", "bank_account_type": "Tipo de cuenta", "bank_account": "Número de cuenta",
    "bonus": "Bonificación", "overtime": "Valor horas extra",
}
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
    for client_id, _, _ in CLIENTS:
        for period in (date(2026, 12, 1), date(2027, 1, 1)):
            data, file_format = payroll_file(client_id, cycle_rows(client_id, period), period)
            (out_dir / f"{client_id}-{period:%Y-%m}.{file_format}").write_bytes(data)
