"""The highlighted copy of the latest round (design 6.7). It is built on request from the stored file and is never
stored."""
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO
from uuid import UUID

import psycopg
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.packaging.custom import StringProperty
from openpyxl.styles import Font, PatternFill

from payrollpilot.checking import round_findings, round_snapshot
from payrollpilot.checks import SEVERITY, SEVERITY_ORDER, Finding
from payrollpilot.corrections import round_corrections
from payrollpilot.crypto import client_cipher
from payrollpilot.fields import STANDING
from payrollpilot.matching import Cell
from payrollpilot.messages import cell_note, column_note, finding_text, leaver_note, message
from payrollpilot.snapshot import Baseline, Snapshot, approved_cycles, baseline_from
from payrollpilot.tables import COPY_MARKER, read_rows
from payrollpilot.uploads import RoundStateConflict, latest_round, latest_status, round_file, round_match
from payrollpilot.values import stored_text, typed_cell

NOTE_AUTHOR = "PayrollPilot"
SHEET_TITLE = "Review"
COLOURS = {"blocking": "FFC7CE", "awaiting_approval": "E4DFEC", "warning": "FFEB9C"}


@dataclass(frozen=True)
class CellMark:
    severity: str
    note: str | None  # None: fill only


def cell_marks(
    findings: list[Finding], snapshot: Snapshot, header_row: int, texts: dict[str, str],
    reasons: dict[tuple[str, str | None], str],
) -> dict[tuple[int, int], CellMark]:
    on_cell: dict[tuple[int, int], list[Finding]] = {}  # the findings with a note on the cell
    severities: dict[tuple[int, int], list[str]] = {}  # every severity that fills the cell
    for finding in findings:
        if finding.level == "row" and finding.check == "possible_leaver":
            continue  # it has no row in the file; the row that leaver_rows adds has the note
        column = snapshot.columns.get(finding.field)
        if finding.level == "row" and finding.row is not None:
            cell = (finding.row, snapshot.columns["employee_id"] if column is None else column)
        elif finding.level == "column" and column is not None:
            cell = (header_row, column)
            for file_row in snapshot.rows:
                severities.setdefault((file_row.row, column), []).append(finding.severity)
        else:
            cell = (header_row, 0)
        on_cell.setdefault(cell, []).append(finding)
        severities.setdefault(cell, []).append(finding.severity)
    marks = {}
    for cell, severity_list in severities.items():
        noted = sorted(on_cell.get(cell, []), key=lambda f: (SEVERITY_ORDER[f.severity], f.check))
        note = None
        if noted:
            lines = [texts[f.id] for f in noted]
            first = noted[0]
            note = (
                cell_note(lines, reasons.get((first.employee_id, first.field)))
                if first.level == "row" else column_note(lines)
            )
        marks[cell] = CellMark(min(severity_list, key=SEVERITY_ORDER.get), note)
    return marks


def leaver_rows(leavers: list[str], baseline: Baseline, columns: dict[str, int]) -> list[list[Cell]]:
    """One row per possible leaver: the employee ID and the standing fields, but no this-cycle amount."""
    width = max(columns.values()) + 1
    result = []
    for employee_id in leavers:
        row: list[Cell] = [None] * width
        row[columns["employee_id"]] = employee_id
        for field, parsed in baseline.employees.get(employee_id, {}).items():
            if field in STANDING and field in columns:
                row[columns[field]] = typed_cell(field, stored_text(parsed))
        result.append(row)
    return result


def _write(sheet, row: int, column: int, value: Cell | Decimal) -> None:
    cell = sheet.cell(row, column, value)
    if isinstance(value, str):
        cell.data_type = "s"  # a client cell that starts with "=" must not become a formula


def build_copy(
    rows: list[list[Cell]], marks: dict[tuple[int, int], CellMark], leavers: list[tuple[list[Cell], str]],
    employee_column: int, marker: str,
) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = SHEET_TITLE
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            if value is not None and value != "":
                _write(sheet, r + 1, c + 1, value)
    for (r, c), mark in marks.items():
        cell = sheet.cell(r + 1, c + 1)
        cell.fill = PatternFill("solid", fgColor=COLOURS[mark.severity])
        if mark.note:
            cell.comment = Comment(mark.note, NOTE_AUTHOR, height=160, width=320)
    for r, (row, note) in enumerate(leavers, start=len(rows)):
        for c, value in enumerate(row):
            if value is not None:
                _write(sheet, r + 1, c + 1, value)
                sheet.cell(r + 1, c + 1).font = Font(italic=True)
                sheet.cell(r + 1, c + 1).fill = PatternFill("solid", fgColor=COLOURS["warning"])
        sheet.cell(r + 1, employee_column + 1).comment = Comment(note, NOTE_AUTHOR, height=160, width=320)
    workbook.custom_doc_props.append(StringProperty(name=COPY_MARKER, value=marker))
    out = BytesIO()
    workbook.save(out)
    return out.getvalue()


def copy_of_round(conn: psycopg.Connection, client_id: str, upload_id: UUID) -> tuple[bytes, str]:
    round_no = latest_round(conn, upload_id)
    status = latest_status(conn, upload_id, round_no)
    if status != "in_review":
        raise RoundStateConflict(status)
    stored = round_findings(conn, client_id, upload_id, round_no)
    cipher = client_cipher(conn, client_id)
    snapshot, _ = round_snapshot(conn, cipher, upload_id, round_no, (stored.mapping_id, stored.mapping_version))
    rows = read_rows(*round_file(conn, cipher, upload_id, round_no))
    period = conn.execute("select period from app.uploads where upload_id = %s", (upload_id,)).fetchone()[0]
    baseline = baseline_from(approved_cycles(conn, cipher, client_id, period))
    texts = {f.id: finding_text(f, stored.headers) for f in stored.findings}
    corrections = round_corrections(conn, cipher, upload_id, round_no, stored.mapping_id, stored.mapping_version)
    reasons = {(c.employee_id, c.field): c.reason for c in corrections if c.outcome == "kept" and c.reason}
    marks = cell_marks(stored.findings, snapshot, round_match(conn, upload_id, round_no).header_row, texts, reasons)
    notes = [
        leaver_note(message(Finding("possible_leaver", SEVERITY["possible_leaver"], "row", employee_id=i),
                            stored.headers))
        for i in stored.possible_leavers
    ]
    leavers = list(zip(leaver_rows(stored.possible_leavers, baseline, snapshot.columns), notes))
    data = build_copy(rows, marks, leavers, snapshot.columns["employee_id"], f"{upload_id}:{round_no}")
    return data, f"{client_id}-{period:%Y-%m}-round-{round_no}.xlsx"
