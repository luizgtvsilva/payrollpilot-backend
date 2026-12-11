import json

import httpx2
import openai
import pytest

from payrollpilot.fields import DESCRIPTIONS, TARGETS
from payrollpilot.gateway import PROMPT, resolve_with_model
from payrollpilot.matching import fingerprint_entries, propose

HEADERS = ["Código empleado", "Ret. mensual", "Nota"]
ALL_TARGETS = {target: DESCRIPTIONS[target] for target in TARGETS}


def table(count=20, headers=HEADERS):
    return [headers] + [[f"EMP{n:04d}", str(1_800_000 + n * 1000), ""] for n in range(count)]


def resolve(rows, previous=None):
    entries = fingerprint_entries(rows[0])
    proposals = propose(entries, [str(h) for h in rows[0]], None, {"codigo empleado": "employee_id"})
    return resolve_with_model(
        model="test/fast", country="CO", rows=rows, header_row=0, proposals=proposals, targets=ALL_TARGETS,
        previous=previous,
    )


def body(call):
    return json.loads(call.messages[1]["content"])


def answer(column, target):
    return {"column": column, "target": target, "reason": "r"}


def test_request_sends_the_unresolved_columns_masked():
    call = resolve(table())
    sent = body(call)
    assert call.messages[0] == {"role": "system", "content": PROMPT}
    assert sent["country"] == "CO"
    assert [c["column"] for c in sent["columns"]] == ["1", "2"]  # the file's column index, not the header
    assert sent["columns"][0] == {
        "column": "1", "header": "Ret. mensual", "samples": ["9999999"] * 5,
        "profile": {"kind": "number", "format": "whole numbers", "empty_share": 0.0, "distinct": 20, "length": [7, 7]},
    }
    assert "employee_id" not in sent["targets"]  # taken by the dictionary
    assert sent["targets"]["ignore"] == DESCRIPTIONS["ignore"]
    assert "previous_mapping" not in sent


def test_small_file_sends_kind_and_format_only():
    assert body(resolve(table(count=19)))["columns"][0] == {
        "column": "1", "header": "Ret. mensual", "profile": {"kind": "number", "format": "whole numbers"},
    }


def test_close_tier_sends_the_previous_mapping():
    previous = {"codigo empleado": "employee_id", "salario": "base_salary"}
    assert body(resolve(table(), previous))["previous_mapping"] == previous


def test_request_is_capped_in_columns_and_text_length(model):
    headers = ["Código empleado"] + [f"{'x' * 300} {n}" for n in range(200)]
    rows = [headers] + [[f"EMP{n:04d}"] + ["9" * 300] * 200 for n in range(20)]
    previous = {f"{n} {'y' * 300}": "ignore" for n in range(200)}
    model.raw = json.dumps({"answers": [answer("61", "base_salary")]})  # the 61st open column is not sent
    call = resolve(rows, previous)
    sent = body(call)
    columns = sent["columns"]
    assert [c["column"] for c in columns] == [str(n) for n in range(1, 61)]
    assert {len(text) for c in columns for text in [c["header"], *c["samples"]]} == {100}
    assert len(sent["previous_mapping"]) == 60 and {len(key) for key in sent["previous_mapping"]} == {100}
    assert len(call.messages[1]["content"]) < 100_000
    assert len(call.answers) == 200 and set(call.answers.values()) == {None}


def test_valid_answers_become_targets(model):
    model.answers = {"Ret. mensual": "base_salary", "Nota": "ignore"}
    call = resolve(table())
    assert (call.model, call.outcome) == ("test/fast-fake", "answered")
    assert call.answers == {"ret mensual": "base_salary", "nota": "ignore"}
    assert call.reasons == {"ret mensual": "fake", "nota": "fake"}


@pytest.mark.parametrize("answers", [
    [answer("1", "salary")],
    [answer("1", "employee_id")],
    [answer("1", "first_name")],
    [answer("1", "base_salary"), answer("2", "base_salary")],
    [answer("1", "base_salary"), answer("1", "bonus")],
    [answer("salario", "base_salary")],
    [answer("0", "base_salary")],
    [answer("ret mensual", "base_salary")],
], ids=["not-allowed", "taken", "kind-misfit", "one-target-twice", "one-column-twice", "not-asked", "resolved-by-code",
        "entry-not-id"])
def test_answers_outside_the_contract_become_unknown(model, answers):
    model.raw = json.dumps({"answers": answers})
    call = resolve(table())
    assert (call.outcome, call.answers["ret mensual"]) == ("answered", None)


@pytest.mark.parametrize("raw", ["not json", '{"answers": [{"column": "2"}]}'])
def test_broken_reply_is_invalid(model, raw):
    model.raw = raw
    call = resolve(table())
    assert (call.outcome, call.raw) == ("invalid", raw)
    assert call.answers == {"ret mensual": None, "nota": None}


def test_failed_call_keeps_the_error_type_only(model):
    model.error = openai.APIConnectionError(request=httpx2.Request("POST", "https://openrouter.ai/api/v1/chat/completions"))
    call = resolve(table())
    assert (call.model, call.outcome, call.raw, call.error) == ("test/fast", "failed", None, "APIConnectionError")
    assert call.answers == {"ret mensual": None, "nota": None}
