import json

import httpx2
import openai
import pytest
from opentelemetry.trace import NoOpTracer, SpanKind, StatusCode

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
    request = httpx2.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    model.error = openai.APIConnectionError(request=request)
    call = resolve(table())
    assert (call.model, call.outcome, call.raw, call.error) == ("test/fast", "failed", None, "APIConnectionError")
    assert call.answers == {"ret mensual": None, "nota": None}


AI_ATTRIBUTES = {"gen_ai.operation.name", "gen_ai.provider.name", "gen_ai.request.model", "gen_ai.response.model",
                 "gen_ai.token.type", "error.type", "payrollpilot.trigger", "payrollpilot.outcome",
                 "payrollpilot.result"}
AI_METRICS = ("gen_ai.client.token.usage", "gen_ai.client.operation.duration", "payrollpilot.model.calls",
              "payrollpilot.model.cost", "payrollpilot.model.columns")


def chat_span(telemetry_data):
    [span] = [s for s in telemetry_data.spans.get_finished_spans() if s.name == "chat test/fast"]
    return span


def test_a_model_call_records_a_chat_span_with_its_usage(model, telemetry_data):
    model.answers = {"Ret. mensual": "base_salary"}
    call = resolve(table())
    sent = len(body(call)["columns"])
    span = chat_span(telemetry_data)
    assert span.kind == SpanKind.CLIENT
    assert dict(span.attributes) == {
        "gen_ai.operation.name": "chat", "gen_ai.provider.name": "openrouter",
        "gen_ai.request.model": "test/fast", "gen_ai.response.model": "test/fast-fake",
        "gen_ai.usage.input_tokens": 812, "gen_ai.usage.output_tokens": 96, "payrollpilot.cost": 0.00042,
        "payrollpilot.trigger": "mapping", "payrollpilot.outcome": "answered",
        "payrollpilot.columns.sent": sent, "payrollpilot.columns.unknown": sent - 1,
        "payrollpilot.call_id": str(call.call_id),
    }


def test_the_ai_metrics_add_up_tokens_cost_and_columns(model, telemetry_data):
    model.answers = {"Ret. mensual": "base_salary"}
    sent = len(body(resolve(table()))["columns"])
    metrics = telemetry_data.collect()
    tokens = {p.attributes["gen_ai.token.type"]: p.sum for p in metrics["gen_ai.client.token.usage"]}
    assert tokens == {"input": 812, "output": 96}
    assert [p.value for p in metrics["payrollpilot.model.cost"]] == [pytest.approx(0.00042)]
    columns = {p.attributes["payrollpilot.result"]: p.value for p in metrics["payrollpilot.model.columns"]}
    assert columns == {"sent": sent, "unknown": sent - 1}
    assert all(set(p.attributes) <= AI_ATTRIBUTES for name in AI_METRICS for p in metrics.get(name, []))


def test_a_failed_call_records_the_error_type_and_no_usage(model, telemetry_data):
    request = httpx2.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    model.error = openai.APIConnectionError(request=request)
    resolve(table())
    span = chat_span(telemetry_data)
    assert (span.status.status_code, span.status.description) == (StatusCode.ERROR, "APIConnectionError")
    assert span.attributes["error.type"] == "APIConnectionError"
    assert span.attributes["payrollpilot.outcome"] == "failed"
    assert not {"gen_ai.usage.input_tokens", "gen_ai.response.model", "payrollpilot.cost"} & set(span.attributes)
    metrics = telemetry_data.collect()
    assert "gen_ai.client.token.usage" not in metrics and "payrollpilot.model.cost" not in metrics
    assert [dict(p.attributes) for p in metrics["payrollpilot.model.calls"]] == [
        {"gen_ai.request.model": "test/fast", "payrollpilot.trigger": "mapping", "payrollpilot.outcome": "failed"}]
    assert [p.attributes["error.type"] for p in metrics["gen_ai.client.operation.duration"]] == ["APIConnectionError"]


def test_a_model_call_without_telemetry_still_answers(model, monkeypatch):
    monkeypatch.setattr("payrollpilot.telemetry.tracer", NoOpTracer())
    model.answers = {"Ret. mensual": "base_salary"}
    assert resolve(table()).outcome == "answered"
