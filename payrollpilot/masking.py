"""Masking and profile functions (design 6.3). The model gateway and the MCP server of plan 8 both use them, so the
masking code exists once (decision 44). Nothing here returns a cell value."""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date

from payrollpilot.matching import DATE, Cell, is_text_cell

# Kept as they are. Every other character that is not a letter or a digit becomes "*": the mask fails closed.
KEEP = " .,-/:;'()@+_&#%"
DATE_SEPARATOR = re.compile(r"[-/.]")
DECIMAL_COMMA = re.compile(r",\d{1,2}$")
DECIMAL_POINT = re.compile(r"\.\d{1,2}$")


@dataclass(frozen=True)
class ColumnProfile:
    kind: str  # "empty", "number", "date" or "text": the most common kind among the filled cells
    format: str | None  # a fact the mask hides, for example "DD/MM/YYYY" or "digits, leading zeros"
    empty_share: float
    distinct: int
    length: tuple[int, int] | None  # shortest and longest value as text: the range without any value (ruling R1)


def mask_cell(value: Cell) -> str:
    """The shape of a cell: letters become A or a, digits become 9 (design 6.3). No detection step."""
    text = "" if value is None else value.isoformat() if isinstance(value, date) else str(value)
    return "".join(_mask_char(char) for char in text)


def cell_kind(value: Cell) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return "empty"
    if isinstance(value, date):  # a datetime is a date too
        return "date"
    if isinstance(value, (int, float)):
        return "number"
    if not isinstance(value, str):  # openpyxl also reads time and timedelta cells
        return "text"
    if DATE.fullmatch(value.strip()):
        return "date"
    return "text" if is_text_cell(value) else "number"


def profile_column(values: list[Cell]) -> ColumnProfile:
    kinds = [cell_kind(value) for value in values]
    filled = [(value, kind) for value, kind in zip(values, kinds) if kind != "empty"]
    empty_share = round((len(values) - len(filled)) / len(values), 2) if values else 1.0
    if not filled:
        return ColumnProfile("empty", None, empty_share, 0, None)
    kind = Counter(kind for _, kind in filled).most_common(1)[0][0]
    texts = [str(value).strip() for value, _ in filled]
    strings = [value.strip() for value, value_kind in filled if value_kind == kind and isinstance(value, str)]
    return ColumnProfile(
        kind, _format(kind, strings), empty_share, len(set(texts)), (min(map(len, texts)), max(map(len, texts))),
    )


def _mask_char(char: str) -> str:
    if char.isdigit():
        return "9"
    if char.isalpha():
        return "A" if char.isupper() else "a"
    return char if char in KEEP else "*"


def _format(kind: str, strings: list[str]) -> str | None:
    """`strings` are the filled cells of the column's kind that are text, not typed cells."""
    if kind == "date":
        return _date_format(strings) if strings else "date cells"
    if kind == "number":
        return _number_format(strings) if strings else "number cells"
    return None


def _date_format(strings: list[str]) -> str:
    separator = DATE_SEPARATOR.search(strings[0]).group()
    parts = [DATE_SEPARATOR.split(text) for text in strings]
    if any(len(first) == 4 for first, _, _ in parts):
        order = ("YYYY", "MM", "DD")
    elif any(int(first) > 12 for first, _, _ in parts):
        order = ("DD", "MM", "YYYY")
    elif any(int(second) > 12 for _, second, _ in parts):
        order = ("MM", "DD", "YYYY")
    else:
        return f"DD{separator}MM{separator}YYYY or MM{separator}DD{separator}YYYY"
    return separator.join(order)


def _number_format(strings: list[str]) -> str:
    if any(DECIMAL_COMMA.search(text) for text in strings):
        return "decimal comma"
    if any(DECIMAL_POINT.search(text) for text in strings):
        return "decimal point"
    if any(len(text) >= 2 and text.startswith("0") for text in strings):
        return "digits, leading zeros"
    return "whole numbers"
