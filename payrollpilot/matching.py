"""Pure matching functions: header row, fingerprint, tier and proposals (design 6.2)."""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from payrollpilot.fields import IGNORE, fits

Cell = str | int | float | date | datetime | None

# Starting values, tuned later with the test set (design 6.2, decision 41).
HEADER_SEARCH_ROWS = 20
MIN_TEXT_CELLS = 3
MIN_TEXT_SHARE = 0.5
CLOSE_OVERLAP = 0.70

# Linear: digits, separators and spaces; the digit itself is checked apart (the old one-regex form backtracked).
NUMBER = re.compile(r"[+-]?[\d.,\s]+")
DATE = re.compile(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}")


@dataclass(frozen=True)
class SavedMapping:
    mapping_id: UUID
    version: int
    header_row: int
    columns: dict[str, str]  # fingerprint entry -> target


@dataclass(frozen=True)
class Proposal:
    entry: str
    header: str
    target: str | None
    source: str | None  # "saved", "dictionary", "model" or None
    needs_confirmation: bool
    reason: str | None = None  # the model's short reason, for the user
    strong: bool = False  # pre-selected on the confirmation screen (is_strong)


def clean_header(value: Cell) -> str:
    """Lower case, no accents, no punctuation, single spaces."""
    text = unicodedata.normalize("NFKD", "" if value is None else str(value))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[\W_]", " ", text).split())


def is_text_cell(value: Cell) -> bool:
    """A string that is not blank, not a number and not a date. CSV cells are all strings, so this matters."""
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    looks_like_number = NUMBER.fullmatch(text) is not None and any(c.isdigit() for c in text)
    return not looks_like_number and not DATE.fullmatch(text)


def fingerprint_entries(header_cells: list[Cell]) -> list[str]:
    """One entry per column: the cleaned header, plus `@<index>` when the same name appears more than once."""
    # ponytail: columns after the last header are not read, so data without a header is not flagged.
    names = [clean_header(cell) for cell in header_cells]
    while names and not names[-1]:
        names.pop()
    counts = Counter(names)
    return [name if counts[name] == 1 else f"{name}@{index}" for index, name in enumerate(names)]


def overlap(entries: list[str], mapping: SavedMapping) -> float:
    """Share of the saved mapping's columns found in the file. Extra file columns do not lower it."""
    return len(set(entries) & mapping.columns.keys()) / len(mapping.columns)


def find_header_row(rows: list[list[Cell]], saved: list[SavedMapping]) -> int | None:
    for mapping in saved:
        if mapping.header_row < len(rows) and overlap(fingerprint_entries(rows[mapping.header_row]), mapping) >= CLOSE_OVERLAP:
            return mapping.header_row
    candidates = rows[:HEADER_SEARCH_ROWS]
    if not candidates:
        return None
    scores = [sum(map(is_text_cell, row)) for row in candidates]
    best = scores.index(max(scores))  # the earliest row on a tie
    filled = sum(cell is not None and str(cell).strip() != "" for cell in candidates[best])
    if scores[best] >= MIN_TEXT_CELLS and scores[best] >= MIN_TEXT_SHARE * filled:
        return best
    return None


def has_header_text(rows: list[list[Cell]]) -> bool:
    """Whether any of the first rows can be a header row: the user can only pick a row with header text."""
    return any(fingerprint_entries(row) for row in rows[:HEADER_SEARCH_ROWS])


def decide_tier(entries: list[str], saved: list[SavedMapping]) -> tuple[str, SavedMapping | None]:
    """`saved` is ordered newest first."""
    if not saved:
        return "new", None
    for mapping in saved:
        if set(mapping.columns) == set(entries):
            # ponytail: the newest of several identical mappings wins; uploader tie-break and user pick come with
            # re-map (plan 5).
            return "exact", mapping
    closest = max(saved, key=lambda mapping: overlap(entries, mapping))  # the newest on a tie
    if overlap(entries, closest) >= CLOSE_OVERLAP:
        return "close", closest
    return "new", None


def propose(
    entries: list[str], headers: list[str], mapping: SavedMapping | None, dictionary: dict[str, str]
) -> list[Proposal]:
    saved = mapping.columns if mapping else {}
    proposals = []
    for entry, header in zip(entries, headers, strict=True):
        if entry in saved:
            proposals.append(Proposal(entry, header, saved[entry], "saved", needs_confirmation=False))
        elif entry in dictionary:
            proposals.append(Proposal(entry, header, dictionary[entry], "dictionary", needs_confirmation=True))
        else:
            proposals.append(Proposal(entry, header, None, None, needs_confirmation=True))
    return proposals


def missing_columns(entries: list[str], mapping: SavedMapping) -> dict[str, str]:
    """Columns of the saved mapping that the file no longer has, with their targets."""
    present = set(entries)
    return {entry: target for entry, target in mapping.columns.items() if entry not in present}


def is_strong(target: str, kind: str, tier: str, missing: dict[str, str]) -> bool:
    """How a proposal shows (design 6.5, O7, ruling R3): code signals decide, never the model's confidence. In a close
    match, a new header that takes a missing column's target is the rename case. Every kind fits `ignore`, so no code
    signal supports it: it is never strong."""
    if target == IGNORE:
        return False
    return fits(target, kind) and (tier != "close" or not missing or target in missing.values())
