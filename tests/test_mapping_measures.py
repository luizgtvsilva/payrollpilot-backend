from payrollpilot.mapping_measures import CASES, Case, measure
from payrollpilot.matching import clean_header
from payrollpilot.seed import CLIENTS, HEADER_DICTIONARY

COUNTRY = {client_id: country for client_id, _, country in CLIENTS}


def test_measures_count_correct_unknown_and_wrong(model):
    cases = [
        Case("co-andes", "base_salary", "Sueldo"),
        Case("it-lumen", "national_id", "CF"),
        Case("it-lumen", "collective_agreement", "Contratto"),
    ]
    model.answers = {"Sueldo": "base_salary", "Contratto": "bank_account_type"}  # CF stays unknown
    assert measure(cases, "test/fast") == {"correct": 1, "unknown": 1, "wrong": 1}


def test_every_case_needs_the_model():
    assert len(CASES) == 20
    assert [c.header for c in CASES if clean_header(c.header) in HEADER_DICTIONARY[COUNTRY[c.client_id]]] == []
