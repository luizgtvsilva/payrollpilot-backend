import time
from datetime import date
from uuid import uuid4

from payrollpilot.matching import (
    SavedMapping, clean_header, decide_tier, find_header_row, fingerprint_entries, is_strong, is_text_cell,
    missing_columns, propose,
)

HEADERS = ["Matricola", "Nome", "Cognome", "Codice fiscale", "IBAN"]
ROW = ["M00001", "Marco", "Rossi", "RSSMRA85T10A562S", "IT60X0542811101000000123456"]
ENTRIES = ["matricola", "nome", "cognome", "codice fiscale", "iban", "ccnl", "livello", "ore settimanali",
           "data assunzione", "retribuzione lorda"]


def mapping(columns, header_row=0):
    return SavedMapping(mapping_id=uuid4(), version=1, header_row=header_row, columns=columns)


SAVED = mapping({e: "ignore" for e in ENTRIES})  # the targets do not matter for the tier


def test_clean_header_removes_case_accents_and_punctuation():
    assert clean_header("  Ret. Mensual ") == "ret mensual"
    assert clean_header("Código_Empleado") == "codigo empleado"
    assert clean_header("Número  de   cuenta") == "numero de cuenta"
    assert clean_header(None) == ""


def test_text_cells_exclude_numbers_and_dates():
    assert is_text_cell("Matricola")
    values = ["", "  ", "1.750.905", "2150,37", "42", "15/03/2020", "2020-03-15", 42, 3.5, date(2020, 3, 15), None]
    assert not any(is_text_cell(v) for v in values)


def test_fingerprint_marks_duplicate_headers_with_their_position():
    cells = ["Nome", "Importo", "Importo", None, "IBAN", None, None]
    assert fingerprint_entries(cells) == ["nome", "importo@1", "importo@2", "", "iban"]


def test_header_row_skips_title_rows():
    rows = [["Lumen Design S.r.l. - Cedolini dicembre 2026"], [], HEADERS, ROW]
    assert find_header_row(rows, saved=[]) == 2


def test_saved_header_row_wins_over_the_text_count():
    banner = ["Payroll", "export", "for", "Lumen", "Design", "December", "only"]
    rows = [banner, HEADERS, ROW]
    saved = [mapping({clean_header(h): "ignore" for h in HEADERS}, header_row=1)]
    assert find_header_row(rows, saved) == 1
    assert find_header_row(rows, saved=[]) == 0  # without history, the banner wins on text count


def test_no_header_row_when_no_row_has_enough_text():
    assert find_header_row([["Totale", 1200.5], [1, 2, 3], ["x", 4, 5, 6]], saved=[]) is None


def test_header_row_needs_text_in_half_of_its_cells():
    assert find_header_row([["a", "b", "c", 1, 2, 3, 4]], saved=[]) is None


def test_same_set_in_another_order_is_exact():
    assert decide_tier(list(reversed(ENTRIES)), [SAVED]) == ("exact", SAVED)


def test_seventy_percent_of_a_saved_mapping_is_close():
    renamed = ENTRIES[:7] + ["ore", "assunto il", "lordo mensile"]
    assert decide_tier(renamed, [SAVED]) == ("close", SAVED)


def test_below_seventy_percent_is_new():
    assert decide_tier(ENTRIES[:6] + ["a", "b", "c", "d"], [SAVED]) == ("new", None)


def test_no_saved_mapping_is_new():
    assert decide_tier(ENTRIES, []) == ("new", None)


def test_extra_columns_do_not_lower_the_overlap():
    assert decide_tier(ENTRIES + ["note", "reparto", "sede"], [SAVED]) == ("close", SAVED)


def test_newest_saved_mapping_wins_a_tie():
    newer = mapping(SAVED.columns)
    assert decide_tier(ENTRIES, [newer, SAVED]) == ("exact", newer)


def test_close_tier_keeps_saved_columns_and_asks_only_for_new_ones():
    saved = mapping({"matricola": "employee_id", "nome": "first_name", "lordo": "base_salary"})
    entries = ["matricola", "nome", "retribuzione lorda", "iban"]
    headers = ["Matricola", "Nome", "Retribuzione lorda", "IBAN"]
    proposals = propose(entries, headers, saved, dictionary={"iban": "bank_account"})
    assert [(p.entry, p.target, p.source, p.needs_confirmation) for p in proposals] == [
        ("matricola", "employee_id", "saved", False),
        ("nome", "first_name", "saved", False),
        ("retribuzione lorda", None, None, True),
        ("iban", "bank_account", "dictionary", True),
    ]
    assert missing_columns(entries, saved) == {"lordo": "base_salary"}


def test_new_tier_uses_the_dictionary_or_leaves_the_column_unknown():
    proposals = propose(["cedula", "ret mensual"], ["Cédula", "Ret. mensual"], None, {"cedula": "national_id"})
    assert [(p.header, p.target, p.source) for p in proposals] == [
        ("Cédula", "national_id", "dictionary"),
        ("Ret. mensual", None, None),
    ]


def test_text_cell_check_is_fast_on_long_near_numbers():
    # The old number pattern backtracked quadratically on a long run of digits with one letter (review I4).
    start = time.perf_counter()
    assert is_text_cell("1" * 50_000 + "x")
    assert time.perf_counter() - start < 1


def test_strength_comes_from_code_signals():
    assert is_strong("base_salary", "number", "new", {})
    assert not is_strong("first_name", "number", "new", {})
    assert is_strong("base_salary", "number", "close", {"ret mensual": "base_salary"})
    assert not is_strong("bonus", "number", "close", {"ret mensual": "base_salary"})
    assert is_strong("bonus", "number", "close", {})


def test_ignore_is_never_strong():
    # Every kind fits `ignore`, so the fit is no signal; a pre-selected `ignore` could hide a salary column.
    assert not is_strong("ignore", "number", "new", {})
