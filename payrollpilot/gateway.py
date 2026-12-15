"""The model gateway for trigger 1 (design 6.3, 8): code builds one masked request, the port makes one call, and code
validates every answer. Every model call goes through `resolve_with_model`; tests replace `complete_json` here."""

import json
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from uuid import UUID, uuid4

import openai
from opentelemetry.trace import Span, SpanKind, Status, StatusCode
from pydantic import BaseModel, ValidationError

from payrollpilot import telemetry
from payrollpilot.fields import IGNORE, fits
from payrollpilot.masking import ColumnProfile, mask_cell, profile_column
from payrollpilot.matching import Cell, Proposal
from payrollpilot.openrouter import ModelReply, complete_json

# Starting values, tuned with the test set.
SMALL_FILE_ROWS = 20  # ruling R2 (O3): in a smaller file, a length or a shape can identify a person
SAMPLE_VALUES = 5
MAX_TEXT_CHARS = 100  # every header, sample and previous-mapping key in a request
MAX_MODEL_COLUMNS = 60
TRIGGER = "mapping"  # the AI trigger that this gateway serves (design 8)
PROVIDER = "openrouter"

PROMPT = """You map the columns of a payroll file to target fields.
The user message is JSON. `columns` lists the columns to map: an ID, the header, a profile that code computed, and sample values.
Sample values are masked by shape: A is an upper-case letter, a is a lower-case letter, 9 is a digit, * is another character. Spaces and common punctuation are kept.
For each column, answer one target from `targets`, or `unknown` when no target fits or you are not sure. `unknown` is a valid answer.
`ignore` means that the payroll change-set does not need the column. Several columns may use `ignore`. Every other target fits at most one column.
`previous_mapping`, when present, is this client's last confirmed mapping for a similar file.
Give a short reason for each answer. Answer every column once, with its ID."""


class ColumnAnswer(BaseModel):
    column: str
    target: str
    reason: str


class MappingAnswer(BaseModel):
    answers: list[ColumnAnswer]


@dataclass(frozen=True)
class ModelCall:
    model: str  # the ID that the reply names; the requested ID when the call failed
    outcome: str  # "answered", "invalid" or "failed"
    messages: list[dict[str, str]]
    raw: str | None
    error: str | None  # the exception type name, never its message
    answers: dict[str, str | None]  # entry -> validated target, None for unknown; every column to resolve
    reasons: dict[str, str]  # entry -> the model's reason, for the answered columns
    call_id: UUID = field(default_factory=uuid4)  # also the ID on the span and in the stored row


def data_rows(rows: list[list[Cell]], header_row: int) -> list[list[Cell]]:
    """The rows after the header row that have at least one filled cell."""
    return [row for row in rows[header_row + 1:] if any(cell is not None and str(cell).strip() for cell in row)]


def column_profiles(data: list[list[Cell]], entries: list[str]) -> dict[str, ColumnProfile]:
    return {
        entry: profile_column([row[index] if index < len(row) else None for row in data])
        for index, entry in enumerate(entries)
    }


def answer_schema(targets: list[str]) -> dict:
    return {
        "type": "object", "additionalProperties": False, "required": ["answers"],
        "properties": {"answers": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["column", "target", "reason"],
            "properties": {
                "column": {"type": "string"},
                "target": {"type": "string", "enum": [*targets, "unknown"]},
                "reason": {"type": "string"},
            },
        }}},
    }


def resolve_with_model(
    *, model: str, country: str, rows: list[list[Cell]], header_row: int, proposals: list[Proposal],
    targets: dict[str, str], previous: dict[str, str] | None,
) -> ModelCall:
    """Asks the model for the proposals that have no target. A failed call or an invalid reply leaves every column
    unknown (ruling R8): the user maps them."""
    data = data_rows(rows, header_row)
    profiles = column_profiles(data, [proposal.entry for proposal in proposals])
    taken = {proposal.target for proposal in proposals if proposal.target and proposal.target != IGNORE}
    free = {target: description for target, description in targets.items() if target not in taken}
    small = len(data) < SMALL_FILE_ROWS
    open_columns = [(index, proposal) for index, proposal in enumerate(proposals) if proposal.target is None]
    asked = open_columns[:MAX_MODEL_COLUMNS]
    columns = [_column(proposal, index, data, profiles[proposal.entry], small) for index, proposal in asked]
    body = {"country": country, "columns": columns, "targets": free}
    if previous is not None:
        body["previous_mapping"] = {
            entry[:MAX_TEXT_CHARS]: target for entry, target in list(previous.items())[:MAX_MODEL_COLUMNS]
        }
    messages = [
        {"role": "system", "content": PROMPT},
        # ensure_ascii=False: a leaked accented value would show as itself, so the masking test can see it.
        {"role": "user", "content": json.dumps(body, ensure_ascii=False)},
    ]
    unknown = {proposal.entry: None for proposal in proposals if proposal.target is None}
    call_id = uuid4()
    reply = None
    attributes = {
        "gen_ai.operation.name": "chat", "gen_ai.provider.name": PROVIDER, "gen_ai.request.model": model,
        "payrollpilot.trigger": TRIGGER, "payrollpilot.call_id": str(call_id),
    }
    with telemetry.span(f"chat {model}", attributes, kind=SpanKind.CLIENT) as span:
        started = time.monotonic()
        try:
            reply = complete_json(model, messages, answer_schema(list(free)))
            parsed = MappingAnswer.model_validate_json(reply.text)
        except openai.OpenAIError as error:
            call = ModelCall(model, "failed", messages, None, type(error).__name__, unknown, {}, call_id)
        except ValidationError:
            call = ModelCall(reply.model, "invalid", messages, reply.text, None, unknown, {}, call_id)
        else:
            sent = {str(index): proposal.entry for index, proposal in asked}
            answers, reasons = _validated(parsed.answers, sent, profiles, free)
            call = ModelCall(reply.model, "answered", messages, reply.text, None, unknown | answers, reasons, call_id)
        _record(span, model, call, reply, time.monotonic() - started, [proposal.entry for _, proposal in asked])
    return call


def _record(
    span: Span, request_model: str, call: ModelCall, reply: ModelReply | None, seconds: float,
    asked: list[str],
) -> None:
    """Sets the outcome on the span and records the AI metrics. Counts, IDs and the error type only: no header, message,
    raw reply or reason."""
    unknown = sum(call.answers[entry] is None for entry in asked)
    span.set_attribute("payrollpilot.outcome", call.outcome)
    span.set_attribute("payrollpilot.columns.sent", len(asked))
    span.set_attribute("payrollpilot.columns.unknown", unknown)
    shared = {
        "gen_ai.operation.name": "chat", "gen_ai.provider.name": PROVIDER, "gen_ai.request.model": request_model,
    }
    duration_attributes = dict(shared)
    if reply is not None:
        span.set_attribute("gen_ai.response.model", reply.model)
        shared["gen_ai.response.model"] = duration_attributes["gen_ai.response.model"] = reply.model
        for token_type, count, attribute in (
            ("input", reply.input_tokens, "gen_ai.usage.input_tokens"),
            ("output", reply.output_tokens, "gen_ai.usage.output_tokens"),
        ):
            if count is not None:
                span.set_attribute(attribute, count)
                telemetry.TOKEN_USAGE.record(count, {**shared, "gen_ai.token.type": token_type})
        if reply.cost is not None:
            span.set_attribute("payrollpilot.cost", reply.cost)
            telemetry.MODEL_COST.add(
                reply.cost, {"gen_ai.request.model": request_model, "payrollpilot.trigger": TRIGGER}
            )
    if call.outcome == "failed":
        span.set_attribute("error.type", call.error)
        span.set_status(Status(StatusCode.ERROR, call.error))
        duration_attributes["error.type"] = call.error
    telemetry.OPERATION_DURATION.record(seconds, duration_attributes)
    telemetry.MODEL_CALLS.add(
        1,
        {"gen_ai.request.model": request_model, "payrollpilot.trigger": TRIGGER, "payrollpilot.outcome": call.outcome},
    )
    telemetry.MODEL_COLUMNS.add(len(asked), {"payrollpilot.trigger": TRIGGER, "payrollpilot.result": "sent"})
    telemetry.MODEL_COLUMNS.add(unknown, {"payrollpilot.trigger": TRIGGER, "payrollpilot.result": "unknown"})


def _column(proposal: Proposal, index: int, data: list[list[Cell]], profile: ColumnProfile, small: bool) -> dict:
    # ponytail: headers are not masked (design 5.6). A data row wins header detection when the header row has more
    # blank or non-text cells than that data row has non-text cells; its cells then go to the model as headers. The
    # upgrade is a user check of a detected header row before a client's first model call.
    # The ID is the column's index: an entry holds the whole cleaned header, which has no length limit.
    column = {"column": str(index), "header": proposal.header[:MAX_TEXT_CHARS]}
    if small:
        column["profile"] = {"kind": profile.kind, "format": profile.format}
    else:
        column["profile"] = asdict(profile)
        column["samples"] = [
            mask_cell(row[index] if index < len(row) else None)[:MAX_TEXT_CHARS] for row in data[:SAMPLE_VALUES]
        ]
    return column


def _validated(
    answers: list[ColumnAnswer], sent: dict[str, str], profiles: dict[str, ColumnProfile], free: dict[str, str],
) -> tuple[dict[str, str | None], dict[str, str]]:
    """Catalogue rows 5–7 and ruling R4. `sent` maps the IDs of the sent columns to their entries. A failed check
    makes the column unknown; there is no retry."""
    answered = Counter(answer.column for answer in answers)
    targets, reasons = {}, {}
    for answer in answers:
        entry = sent.get(answer.column)
        if entry is None:
            continue
        reasons[entry] = answer.reason
        valid = (
            answered[answer.column] == 1
            and answer.target in free  # "unknown" and taken targets are not in it
            and fits(answer.target, profiles[entry].kind)
        )
        targets[entry] = answer.target if valid else None
    used = Counter(target for target in targets.values() if target and target != IGNORE)
    return {column: None if target and used[target] > 1 else target for column, target in targets.items()}, reasons
