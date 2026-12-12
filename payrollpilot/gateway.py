"""The model gateway for trigger 1 (design 6.3, 8): code builds one masked request, the port makes one call, and code
validates every answer. Every model call goes through `resolve_with_model`; tests replace `complete_json` here."""

import json
from collections import Counter
from dataclasses import asdict, dataclass

import openai
from pydantic import BaseModel, ValidationError

from payrollpilot.fields import IGNORE, fits
from payrollpilot.masking import ColumnProfile, mask_cell, profile_column
from payrollpilot.matching import Cell, Proposal
from payrollpilot.openrouter import complete_json

# Starting values, tuned with the test set.
SMALL_FILE_ROWS = 20  # ruling R2 (O3): in a smaller file, a length or a shape can identify a person
SAMPLE_VALUES = 5
MAX_TEXT_CHARS = 100  # every header, sample and previous-mapping key in a request
MAX_MODEL_COLUMNS = 60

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
    try:
        reply = complete_json(model, messages, answer_schema(list(free)))
    except openai.OpenAIError as error:
        return ModelCall(model, "failed", messages, None, type(error).__name__, unknown, {})
    try:
        parsed = MappingAnswer.model_validate_json(reply.text)
    except ValidationError:
        return ModelCall(reply.model, "invalid", messages, reply.text, None, unknown, {})
    sent = {str(index): proposal.entry for index, proposal in asked}
    answers, reasons = _validated(parsed.answers, sent, profiles, free)
    return ModelCall(reply.model, "answered", messages, reply.text, None, unknown | answers, reasons)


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
