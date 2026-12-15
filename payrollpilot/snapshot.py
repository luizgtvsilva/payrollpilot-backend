"""The snapshot of a mapped file, the baseline of the approved cycles and the comparison of the two."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import median

import psycopg
from cryptography.fernet import Fernet

from payrollpilot.crypto import open_json
from payrollpilot.fields import FIELD_TYPES, FIELDS, IGNORE, NUMERIC_FIELDS, STANDING
from payrollpilot.matching import Cell, fingerprint_entries
from payrollpilot.values import Parsed, parse, parse_stored


@dataclass(frozen=True)
class FileRow:
    row: int  # the index in the rows of read_rows
    values: dict[str, Parsed]


@dataclass(frozen=True)
class Snapshot:
    rows: list[FileRow]
    columns: dict[str, int]  # field to column index
    headers: dict[str, str]  # field to the file's header text


@dataclass(frozen=True)
class Stats:
    count: int
    median: Decimal
    min: Decimal
    max: Decimal


@dataclass(frozen=True)
class Baseline:
    period: date | None
    employees: dict[str, dict[str, Parsed]]
    history: dict[str, list[Decimal]]  # every money and hours value of every approved cycle


@dataclass(frozen=True)
class Change:
    row: int
    employee_id: str
    field: str
    old: Parsed
    new: Parsed


@dataclass(frozen=True)
class Comparison:
    known: dict[str, FileRow]
    joiners: dict[str, FileRow]
    possible_leavers: list[str]
    changes: list[Change]
    duplicates: list[FileRow]


def _filled(cell: Cell) -> bool:
    return cell is not None and not (isinstance(cell, str) and not cell.strip())


def read_snapshot(
    rows: list[list[Cell]], header_row: int, mapping: dict[str, str], profiles: dict[str, dict]
) -> Snapshot:
    """`mapping` is entry to target and `profiles` is entry to the stored profile; its format guides the parser."""
    entries = fingerprint_entries(rows[header_row])
    columns, headers, formats = {}, {}, {}
    for index, entry in enumerate(entries):
        target = mapping.get(entry)
        if target and target != IGNORE:
            columns[target] = index
            headers[target] = str(rows[header_row][index]).strip()
            formats[target] = (profiles.get(entry) or {}).get("format")
    file_rows = []
    for number in range(header_row + 1, len(rows)):
        row = rows[number]
        if not any(_filled(cell) for cell in row):
            continue
        values = {
            field: parse(FIELD_TYPES[field], row[index] if index < len(row) else None, formats[field])
            for field, index in columns.items()
        }
        file_rows.append(FileRow(number, values))
    return Snapshot(file_rows, columns, headers)


def approved_cycles(
    conn: psycopg.Connection, cipher: Fernet, client_id: str, before: date
) -> dict[date, list[dict[str, str]]]:
    cycles: dict[date, list[dict[str, str]]] = {}
    for period, payload in conn.execute(
        "select period, payload from app.approved_cycle_rows where client_id = %s and period < %s"
        " order by period, employee_id",
        (client_id, before),
    ):
        cycles.setdefault(period, []).append(open_json(cipher, payload))
    return cycles


def baseline_from(cycles: dict[date, list[dict[str, str]]]) -> Baseline:
    if not cycles:
        return Baseline(None, {}, {})
    period = max(cycles)
    employees = {
        parse_stored("employee_id", row["employee_id"]).value: {
            field: parse_stored(field, row.get(field)) for field in FIELDS
        }
        for row in cycles[period]
    }
    history: dict[str, list[Decimal]] = {}
    for rows in cycles.values():
        for row in rows:
            for field in NUMERIC_FIELDS:
                parsed = parse_stored(field, row.get(field))
                if parsed.value is not None:
                    history.setdefault(field, []).append(parsed.value)
    return Baseline(period, employees, history)


def value_stats(values: list[Decimal]) -> Stats | None:
    if not values:
        return None
    return Stats(len(values), median(values), min(values), max(values))


def monthly_history(cycles: dict[date, list[dict[str, str]]]) -> dict[str, list[tuple[date, Stats]]]:
    """Per numeric field, the stats of each approved month in date order; a month without a value is left out."""
    history: dict[str, list[tuple[date, Stats]]] = {field: [] for field in NUMERIC_FIELDS}
    for period in sorted(cycles):
        for field in NUMERIC_FIELDS:
            values = [p.value for row in cycles[period] if (p := parse_stored(field, row.get(field))).value is not None]
            if (stats := value_stats(values)) is not None:
                history[field].append((period, stats))
    return history


def compare(snapshot: Snapshot, baseline: Baseline) -> Comparison:
    first: dict[str, FileRow] = {}
    duplicates = []
    for file_row in snapshot.rows:
        key = file_row.values.get("employee_id")
        if key is None or not key.ok or key.value is None:
            continue
        if key.value in first:
            duplicates.append(file_row)
        else:
            first[key.value] = file_row
    if baseline.period is None:  # nothing to compare with (R12)
        return Comparison({}, {}, [], [], duplicates)
    known = {i: r for i, r in first.items() if i in baseline.employees}
    joiners = {i: r for i, r in first.items() if i not in baseline.employees}
    changes = []
    for employee_id, file_row in known.items():
        for field in sorted(STANDING & file_row.values.keys()):
            new, old = file_row.values[field], baseline.employees[employee_id][field]
            # An empty cell is not a change: a snapshot cannot clear a value (R14).
            if new.ok and new.value is not None and new.value != old.value:
                changes.append(Change(file_row.row, employee_id, field, old, new))
    return Comparison(known, joiners, sorted(set(baseline.employees) - set(first)), changes, duplicates)
