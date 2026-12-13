import zipfile
from datetime import date
from io import BytesIO

import openpyxl
import pytest
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.packaging.custom import StringProperty

from payrollpilot import tables
from payrollpilot.demo_files import payroll_file
from payrollpilot.matching import find_header_row, fingerprint_entries
from payrollpilot.seed import EMPLOYEES_PER_CLIENT, HEADER_DICTIONARY, employees_of
from payrollpilot.tables import COPY_MARKER, UnreadableFile, copy_marker, read_notes, read_rows, sheet_names


def saved(wb: Workbook) -> bytes:
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def workbook(*sheets) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets:
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append(row)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def test_csv_with_semicolons_and_accents():
    data = "Código empleado;Nombres;Ret. mensual\nEMP0001;Andrés;1751000\n".encode("utf-8-sig")
    assert read_rows(data, "csv", None) == [
        ["Código empleado", "Nombres", "Ret. mensual"],
        ["EMP0001", "Andrés", "1751000"],
    ]


def test_csv_exported_as_windows_1252():
    data = "Cédula;Número de cuenta\n12345678;0012345678\n".encode("cp1252")
    assert read_rows(data, "csv", None)[0] == ["Cédula", "Número de cuenta"]


def test_sheet_names_and_rows_of_the_chosen_sheet():
    data = workbook(("Dicembre", [["Matricola"], ["M00001"]]), ("Note", [["x"]]))
    assert sheet_names(data) == ["Dicembre", "Note"]
    assert read_rows(data, "xlsx", "Note") == [["x"]]


def test_workbooks_are_parsed_with_defusedxml():
    assert openpyxl.DEFUSEDXML is True


def test_workbook_that_unpacks_too_large_is_refused(monkeypatch):
    monkeypatch.setattr(tables, "MAX_UNPACKED_BYTES", 1000)
    data = workbook(("Dicembre", [["x" * 50] for _ in range(100)]))
    with pytest.raises(ValueError):
        sheet_names(data)
    with pytest.raises(ValueError):
        read_rows(data, "xlsx", None)


def test_demo_files_have_the_header_row_where_expected():
    for client_id, header_row in [("co-andes", 0), ("it-lumen", 2)]:
        data, file_format = payroll_file(client_id, employees_of(client_id), date(2026, 12, 1))
        rows = read_rows(data, file_format, None)
        assert find_header_row(rows, saved=[]) == header_row
        assert len(rows) == header_row + 1 + EMPLOYEES_PER_CLIENT


def test_only_the_salary_header_of_each_demo_file_is_outside_the_dictionary():
    for client_id, country, salary in [("co-andes", "CO", "ret mensual"), ("it-lumen", "IT", "retribuzione lorda")]:
        data, file_format = payroll_file(client_id, employees_of(client_id), date(2026, 12, 1))
        rows = read_rows(data, file_format, None)
        entries = fingerprint_entries(rows[find_header_row(rows, saved=[])])
        assert [e for e in entries if e not in HEADER_DICTIONARY[country]] == [salary]


def test_a_range_with_too_many_rows_is_refused(monkeypatch):
    # A small file can declare a huge range (review C1). Empty rows count, so the cap stops it early.
    monkeypatch.setattr(tables, "MAX_CELLS", 10_000)
    wb = Workbook()
    wb.active["A1"] = "Matricola"
    wb.active["A20000"] = "x"
    out = BytesIO()
    wb.save(out)
    with pytest.raises(UnreadableFile):
        read_rows(out.getvalue(), "xlsx", None)


def test_one_stray_cell_far_to_the_right_keeps_the_file_readable(monkeypatch):
    monkeypatch.setattr(tables, "MAX_CELLS", 20_000)
    data = workbook(("Cedolini", [["Matricola", "Nome"], ["M00001", "Marco"], ["M00002", "Giulia"]]))
    wb = openpyxl.load_workbook(BytesIO(data))
    wb.active["XFD1"] = "note"
    out = BytesIO()
    wb.save(out)
    rows = read_rows(out.getvalue(), "xlsx", None)
    assert rows[1:] == [["M00001", "Marco"], ["M00002", "Giulia"]]


def workbook_with_text_in_a_number_cell(text: str) -> bytes:
    # openpyxl raises with the cell text in its message when a number cell holds text.
    data = workbook(("Cedolini", [["Matricola", "Importo"], ["M00001", 12345]]))
    out = BytesIO()
    with zipfile.ZipFile(BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for entry in source.infolist():
            content = source.read(entry.filename)
            if entry.filename == "xl/worksheets/sheet1.xml":
                content = content.replace(b"<v>12345</v>", f"<v>{text}</v>".encode())
            target.writestr(entry, content)
    return out.getvalue()


def test_parse_errors_carry_no_cell_value():
    with pytest.raises(UnreadableFile) as error:
        read_rows(workbook_with_text_in_a_number_cell("IT60X0542811101000000123456"), "xlsx", None)
    assert "IT60X" not in str(error.value)
    assert error.value.__cause__ is None and error.value.__suppress_context__


def test_notes_and_the_copy_marker_are_read_back():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Id", "Salary"])
    sheet.append(["E1", 100])
    sheet["B2"].comment = Comment("Too high.\nReason: agreed", "PayrollPilot")
    workbook.custom_doc_props.append(StringProperty(name=COPY_MARKER, value="u:1"))
    data = saved(workbook)
    assert read_notes(data, None, rows=2, columns=2) == {(1, 1): "Too high.\nReason: agreed"}
    assert copy_marker(data) == "u:1"
    assert copy_marker(saved(Workbook())) is None


def test_a_broken_file_gives_unreadable_for_notes_and_marker():
    with pytest.raises(UnreadableFile):
        read_notes(b"not a workbook", None, rows=1, columns=1)
    with pytest.raises(UnreadableFile):
        copy_marker(b"not a workbook")


def test_control_characters_are_removed_from_cells():
    # openpyxl refuses them when the highlighted copy is written.
    assert read_rows(b"id,name\n1,a\x01b\n", "csv", None) == [["id", "name"], ["1", "ab"]]
