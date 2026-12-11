"""Mapping measures on a test set of header variants (design 6.4, 9.5 step 5): correct, unknown and wrong answers.

Calls the real model: `uv run --env-file .env python -m payrollpilot.mapping_measures [model]`. The default model is
OPENROUTER_FAST_MODEL. Synthetic data only.
"""

import os
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date

from payrollpilot.demo_files import ANDES_HEADERS, LUMEN_HEADERS, payroll_file
from payrollpilot.gateway import resolve_with_model
from payrollpilot.matching import clean_header, find_header_row, fingerprint_entries, propose
from payrollpilot.seed import CLIENTS, HEADER_DICTIONARY, employees_of
from payrollpilot.tables import read_rows
from payrollpilot.uploads import ALL_TARGETS

PERIOD = date(2026, 12, 1)
COUNTRY = {client_id: country for client_id, _, country in CLIENTS}
DEMO_HEADERS = {"co-andes": ANDES_HEADERS, "it-lumen": LUMEN_HEADERS}


@dataclass(frozen=True)
class Case:
    client_id: str
    field: str  # the demo column to rename; the right target
    header: str  # the header in the test file, outside the seeded dictionary


CASES = [
    Case("co-andes", "base_salary", "Ret. mensual"),
    Case("co-andes", "base_salary", "Salario básico"),
    Case("co-andes", "base_salary", "Sueldo"),
    Case("co-andes", "national_id", "Doc. identidad"),
    Case("co-andes", "start_date", "Fecha ingreso"),
    Case("co-andes", "bank_account", "Nro. cuenta"),
    Case("co-andes", "bank_code", "Cód. banco"),
    Case("co-andes", "bank_account_type", "Tipo cta."),
    Case("co-andes", "weekly_hours", "Jornada semanal"),
    Case("co-andes", "employee_id", "ID empleado"),
    Case("it-lumen", "base_salary", "Retribuzione lorda"),
    Case("it-lumen", "base_salary", "Stipendio base"),
    Case("it-lumen", "base_salary", "Paga base"),
    Case("it-lumen", "national_id", "CF"),
    Case("it-lumen", "start_date", "Data di assunzione"),
    Case("it-lumen", "bank_account", "Coordinate bancarie"),
    Case("it-lumen", "weekly_hours", "Orario settimanale"),
    Case("it-lumen", "collective_agreement", "Contratto"),
    Case("it-lumen", "level", "Inquadramento"),
    Case("it-lumen", "employee_id", "Codice dipendente"),
]


def measure(cases: list[Case], model: str) -> dict[str, int]:
    """Runs each case through the job's own functions and prints one line per case."""
    counts = Counter({"correct": 0, "unknown": 0, "wrong": 0})
    for case in cases:
        target = _answer(case, model)
        outcome = "unknown" if target is None else "correct" if target == case.field else "wrong"
        counts[outcome] += 1
        print(f"{case.client_id:9} {case.header:20} expected={case.field:21} answer={target} {outcome}")
    return dict(counts)


def _answer(case: Case, model: str) -> str | None:
    """The validated target for the case's column: the same path as the matching job, for a client's first file."""
    country = COUNTRY[case.client_id]
    headers = DEMO_HEADERS[case.client_id] | {case.field: case.header}
    data, file_format = payroll_file(case.client_id, employees_of(case.client_id), PERIOD, headers)
    rows = read_rows(data, file_format, None)
    header_row = find_header_row(rows, [])
    entries = fingerprint_entries(rows[header_row])
    cells = ["" if cell is None else str(cell) for cell in rows[header_row][: len(entries)]]
    call = resolve_with_model(
        model=model, country=country, rows=rows, header_row=header_row,
        proposals=propose(entries, cells, None, HEADER_DICTIONARY[country]), targets=ALL_TARGETS, previous=None,
    )
    return call.answers.get(clean_header(case.header))


if __name__ == "__main__":
    print(measure(CASES, sys.argv[1] if len(sys.argv) > 1 else os.environ["OPENROUTER_FAST_MODEL"]))
