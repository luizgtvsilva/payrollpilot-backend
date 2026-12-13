"""Reads an uploaded CSV, or one sheet of a workbook, into rows. Uploaded files are untrusted input."""

import csv
import io
import zipfile
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager

from openpyxl import load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.workbook import Workbook

from payrollpilot.matching import Cell

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_UNPACKED_BYTES = 100 * 1024 * 1024  # a small .xlsx can unpack to gigabytes (a zip bomb)
# A file of a few thousand employees stays far below this. A small workbook can declare a huge range; the cap stops
# reading it early instead of padding millions of cells.
MAX_CELLS = 1_000_000
# The xlsx document property of the highlighted copy: "<upload_id>:<round>" of the round it was made from (R2).
COPY_MARKER = "payrollpilot_copy"


class UnreadableFile(ValueError):
    """The file cannot be read. The message is our own reason or the error type, never a cell value."""


@contextmanager
def _unreadable_on_error() -> Iterator[None]:
    try:
        yield
    except UnreadableFile:
        raise
    except Exception as error:  # untrusted file: any failure means unreadable, and library messages can quote cells
        raise UnreadableFile(type(error).__name__) from None


def sheet_names(data: bytes) -> list[str]:
    with _unreadable_on_error():
        workbook = _open_workbook(data)
        try:
            return workbook.sheetnames
        finally:
            workbook.close()


def read_rows(data: bytes, file_format: str, sheet: str | None) -> list[list[Cell]]:
    """All rows of the CSV, or of the named sheet (the first sheet when `sheet` is None). Raises UnreadableFile."""
    with _unreadable_on_error():
        if file_format == "csv":
            return _capped(_csv_rows(data))
        workbook = _open_workbook(data)
        try:
            worksheet = workbook[sheet] if sheet else workbook.worksheets[0]
            worksheet.reset_dimensions()  # pad each row to its own last cell, not to the declared range
            return _capped(worksheet.iter_rows(values_only=True))
        finally:
            workbook.close()


def copy_marker(data: bytes) -> str | None:
    """The workbook's COPY_MARKER document property, or None. Raises UnreadableFile."""
    with _unreadable_on_error():
        workbook = _open_workbook(data)
        try:
            return next((p.value for p in workbook.custom_doc_props if p.name == COPY_MARKER), None)
        finally:
            workbook.close()


def read_notes(data: bytes, sheet: str | None, rows: int, columns: int) -> dict[tuple[int, int], str]:
    """The note text of each cell among the first `rows` x `columns` cells of the sheet (the first sheet when `sheet`
    is None), keyed by 0-based row and column as in read_rows. Raises UnreadableFile."""
    with _unreadable_on_error():
        # ponytail: read-only mode has no notes, so this loads every sheet in full, bounded only by the unpack cap
        # (about 9 s and 400 MB for a 1,000,000-cell workbook, probe). The check job calls it only for a file with the
        # copy marker, never for a client's own workbook; a user can still add sheets to the copy or copy the marker
        # into another file. Upgrade: read the sheet's comments part from the zip.
        workbook = _open_workbook(data, read_only=False)
        try:
            worksheet = workbook[sheet] if sheet else workbook.worksheets[0]
            return {
                (cell.row - 1, cell.column - 1): cell.comment.text
                for row in worksheet.iter_rows(max_row=rows, max_col=columns) for cell in row if cell.comment
            }
        finally:
            workbook.close()


def _open_workbook(data: bytes, read_only: bool = True) -> Workbook:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > MAX_UNPACKED_BYTES:
            raise UnreadableFile("the workbook is too large when unpacked")
    # ponytail: data_only reads cached formula results; a never-calculated workbook gives empty cells.
    return load_workbook(io.BytesIO(data), read_only=read_only, data_only=True)


def _capped(rows: Iterable[Sequence[Cell]]) -> list[list[Cell]]:
    table, cells = [], 0
    for row in rows:
        cells += max(len(row), 1)  # an empty row counts, so a huge range cannot hide in empty rows
        if cells > MAX_CELLS:
            raise UnreadableFile(f"the table has more than {MAX_CELLS} cells")
        # Control characters cannot be written to a workbook; removing them here keeps every reader on the same value.
        table.append([ILLEGAL_CHARACTERS_RE.sub("", cell) if isinstance(cell, str) else cell for cell in row])
    return table


def _csv_rows(data: bytes) -> Iterator[list[str]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")  # Excel's "CSV" export on Windows
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return csv.reader(io.StringIO(text), dialect)
