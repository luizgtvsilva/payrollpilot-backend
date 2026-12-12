"""Typed cells to comparable values. Parsers are total: every cell type gives a Parsed, never an exception."""
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from payrollpilot.fields import FIELD_TYPES

AMOUNT = re.compile(r"[+-]?\d+(\.\d+)?")


@dataclass(frozen=True)
class Parsed:
    value: str | Decimal | date | None  # None: the cell is empty
    ok: bool  # False: the cell has a value that does not parse
    text: str  # the cell as stripped text, for messages


def _whole(cell: object) -> bool:
    return isinstance(cell, float) and cell.is_integer()


def _amount(text: str, column_format: str | None) -> Decimal | None:
    text = text.replace(" ", "").replace("$", "").replace("€", "")
    if column_format == "decimal comma":
        text = text.replace(".", "").replace(",", ".")
    elif column_format == "decimal point":
        text = text.replace(",", "")
    else:  # a column with a decimal point has the format "decimal point", so this drops thousands separators only
        text = text.replace(".", "").replace(",", "")
    return Decimal(text) if AMOUNT.fullmatch(text) else None


def _day(text: str, column_format: str | None) -> date | None:
    parts = re.split(r"[-/.]", text)
    if len(parts) != 3 or not all(p.isascii() and p.isdigit() for p in parts):
        return None
    if len(parts[0]) == 4:
        year, month, day = parts
    elif column_format and column_format.startswith("MM"):
        month, day, year = parts
    else:  # day first, also for an ambiguous column (R11)
        day, month, year = parts
    if len(year) != 4:
        return None
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def parse(field_type: str, cell: object, column_format: str | None) -> Parsed:
    text = "" if cell is None else str(cell).strip()
    if text == "" and (cell is None or isinstance(cell, str)):
        return Parsed(None, True, "")
    value: str | Decimal | date | None = None
    if field_type == "text":
        if isinstance(cell, (date, datetime)):
            value = cell.date().isoformat() if isinstance(cell, datetime) else cell.isoformat()
        elif _whole(cell):
            value = str(int(cell))
        else:
            value = unicodedata.normalize("NFC", text)
    elif isinstance(cell, bool):  # before int: bool is a subclass of int
        pass
    elif field_type == "id":
        if isinstance(cell, str):
            value = "".join(text.split()).upper()  # as validators._clean: printed IBANs have spaces
        elif isinstance(cell, int) or _whole(cell):
            value = str(int(cell))
    elif field_type in ("money", "hours"):
        if isinstance(cell, (int, float)):
            number = Decimal(str(cell))
            value = number if number.is_finite() else None
        elif isinstance(cell, str):
            value = _amount(text, column_format)
    elif field_type == "date":
        if isinstance(cell, datetime):
            value = cell.date()
        elif isinstance(cell, date):
            value = cell
        elif isinstance(cell, str):
            value = _day(text, column_format)
    return Parsed(value, value is not None, text)


def parse_stored(field: str, text: str | None) -> Parsed:
    """The stored baseline form: a decimal point and ISO dates."""
    field_type = FIELD_TYPES[field]
    column_format = {"money": "decimal point", "hours": "decimal point", "date": "YYYY-MM-DD"}.get(field_type)
    return parse(field_type, text, column_format)


def amount_text(value: Decimal) -> str:
    """18,000,000 and 2,345.67: two decimals only when the amount has cents."""
    return f"{value:,.2f}" if value != value.to_integral_value() else f"{value:,.0f}"
