"""Telemetry carries IDs and counts only (design 5.6, 5.7)."""
import logging
import re
from collections import Counter
from datetime import date

import pytest
from fastapi.testclient import TestClient
from opentelemetry.trace import StatusCode

from payrollpilot.api import app
from payrollpilot.db import client_transaction
from payrollpilot.demo_files import ANDES_HEADERS, payroll_file, scenario_rows
from payrollpilot.tables import read_rows

pytestmark = pytest.mark.usefixtures("fresh_db")
api = TestClient(app)
ANA = {"X-User-Id": "ana"}
DEC = date(2026, 12, 1)


def december(model):
    model.answers = {ANDES_HEADERS["base_salary"]: "base_salary"}
    data, _ = payroll_file("co-andes", scenario_rows(DEC), DEC, ANDES_HEADERS)
    response = api.post("/clients/co-andes/uploads", headers=ANA, data={"period": "2026-12"},
                        files={"file": ("andes.csv", data)})
    assert response.status_code == 202
    return response.json()["upload_id"], data


def confirm(upload_id):
    view = api.get(f"/uploads/{upload_id}/mapping", headers=ANA).json()
    columns = {c["entry"]: c["target"] for c in view["columns"] if c["needs_confirmation"]}
    assert api.post(f"/uploads/{upload_id}/mapping/confirm", headers=ANA,
                    json={"round": view["round"], "columns": columns}).status_code == 200


def cells(data: bytes) -> set[str]:
    """Every cell of a CSV file with 6 or more characters: shorter ones match IDs and counts by chance."""
    # Read as the product reads it: the demo CSV uses ";" and starts with a BOM, which csv.reader's defaults miss.
    return {c.strip() for row in read_rows(data, "csv", None) for c in row if len(c.strip()) >= 6}


def leaks(cell: str, text: str) -> bool:
    """A numeric cell can sit inside a float or a UUID by chance, so it must stand alone between non-digits."""
    if cell.isdigit():
        return re.search(rf"(?<!\d){re.escape(cell)}(?!\d)", text) is not None
    return cell in text


def telemetry_text(data) -> str:
    """Every string that telemetry would export. It drains the metric reader through collect(): call it once, last."""
    # Spans: name, status description, attribute values, event names and event attribute values.
    # Logs: body and attribute values. Metrics: names and data point attribute values (one collect()).
    texts = []
    for span in data.spans.get_finished_spans():
        texts += [span.name, span.status.description or "", *map(str, span.attributes.values())]
        for event in span.events:
            texts += [event.name, *map(str, event.attributes.values())]
    for record in data.logs.get_finished_logs():
        texts += [str(record.log_record.body), *map(str, (record.log_record.attributes or {}).values())]
    for name, points in data.collect().items():
        texts += [name, *(str(value) for point in points for value in point.attributes.values())]
    return "\n".join(texts)


def test_no_cell_value_reaches_telemetry(model, telemetry_data, caplog):
    caplog.set_level(logging.INFO)  # the root logger lets INFO records reach the telemetry handler, as in the services
    upload_id, data = december(model)
    confirm(upload_id)
    api.get(f"/uploads/{upload_id}/review-copy", headers=ANA)
    assert api.post(f"/uploads/{upload_id}/rounds", headers=ANA,
                    files={"file": ("andes.csv", data)}).status_code == 202
    api.get(f"/uploads/{upload_id}/findings", headers=ANA)
    api.get(f"/uploads/{upload_id}/sign-off", headers=ANA)
    text = telemetry_text(telemetry_data)
    # Positive controls: a walk that reads too little would pass the leak check.
    assert upload_id in text  # span attributes
    assert "unwrapped data key client_id=co-andes" in text  # log bodies
    assert "payrollpilot.upload.status" in text  # metric names
    assert ANDES_HEADERS["first_name"] in cells(data)  # cells are single cells, not whole lines
    assert sorted(c for c in cells(data) if leaks(c, text)) == []


def test_one_upload_request_traces_the_job_and_the_sql(model, telemetry_data):
    upload_id, _ = december(model)
    spans = telemetry_data.spans.get_finished_spans()
    assert "POST /clients/{client_id}/uploads" in {s.name for s in spans}
    [match] = [s for s in spans if s.name == "match_round"]
    assert dict(match.attributes) == {
        "payrollpilot.upload_id": upload_id, "payrollpilot.round": 1, "payrollpilot.client_id": "co-andes"}
    [request] = [s for s in spans if s.name == "POST /clients/{client_id}/uploads"]
    assert any(
        s.context.trace_id == request.context.trace_id
        and "postgresql" in (s.attributes.get("db.system"), s.attributes.get("db.system.name"))
        for s in spans
    )


def test_a_failing_check_job_records_the_error_type_only(model, telemetry_data, monkeypatch):
    secret = scenario_rows(DEC)[0]["national_id"]

    def broken(*args, **kwargs):
        raise ValueError(f"cannot read {secret}")

    monkeypatch.setattr("payrollpilot.checking.run_checks", broken)
    upload_id, _ = december(model)
    confirm(upload_id)
    assert api.get(f"/uploads/{upload_id}", headers=ANA).json()["status"] == "check_failed"
    [failed] = [s for s in telemetry_data.spans.get_finished_spans()
                if s.name == "check_round" and s.status.status_code == StatusCode.ERROR]
    assert failed.status.description == "ValueError"
    assert failed.attributes["error.type"] == "ValueError"
    assert secret not in telemetry_text(telemetry_data)


def test_the_stored_call_carries_the_span_call_id(model, telemetry_data):
    december(model)
    [chat] = [s for s in telemetry_data.spans.get_finished_spans() if s.name.startswith("chat ")]
    with client_transaction("co-andes") as conn:
        assert [str(i) for (i,) in conn.execute("select call_id from app.model_calls")] == [
            chat.attributes["payrollpilot.call_id"]]


def test_an_upload_counts_its_statuses_its_tier_and_its_findings(model, telemetry_data):
    upload_id, _ = december(model)
    confirm(upload_id)
    metrics = telemetry_data.collect()
    statuses = {p.attributes["payrollpilot.status"]: p.value for p in metrics["payrollpilot.upload.status"]}
    assert statuses == {"received": 1, "awaiting_mapping": 1, "checking": 1, "in_review": 1}
    tier = api.get(f"/uploads/{upload_id}", headers=ANA).json()["tier"]
    assert [(dict(p.attributes), p.value) for p in metrics["payrollpilot.match.tier"]] == [
        ({"payrollpilot.tier": tier}, 1)]
    [ready] = metrics["payrollpilot.round.time_to_user"]
    assert dict(ready.attributes) == {"payrollpilot.status": "awaiting_mapping"}
    assert ready.count == 1 and ready.sum >= 0
    groups = api.get(f"/uploads/{upload_id}/findings", headers=ANA).json()["groups"]
    expected = Counter((g["check"], g["severity"]) for g in groups for _ in g["items"])
    found = {(p.attributes["payrollpilot.check"], p.attributes["payrollpilot.severity"]): p.value
             for p in metrics["payrollpilot.findings"]}
    assert found == dict(expected)
    assert {p.attributes["payrollpilot.country"] for p in metrics["payrollpilot.findings"]} == {"CO"}
