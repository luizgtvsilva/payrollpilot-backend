"""Corrections (design 6.6): fix kinds, the round compare, the stored corrections and the same-pattern lookup.
Nothing here changes a value."""
import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import psycopg
from cryptography.fernet import Fernet

from payrollpilot.checks import SEVERITY, SEVERITY_ORDER, Finding
from payrollpilot.crypto import open_json, seal_json
from payrollpilot.fields import FIELD_TYPES
from payrollpilot.matching import SavedMapping
from payrollpilot.snapshot import FileRow, Snapshot
from payrollpilot.values import Parsed, amount_text

FIX_KINDS = ("moved_column", "scaled_power_of_10", "digits_swapped", "day_month_swapped", "other")
SCALES = (Decimal(10), Decimal(100), Decimal(1000))
REASON_MAX = 500
NO_CHECK = "none"
REASON_MARKER = re.compile(r"reason:", re.IGNORECASE)


def _empty(parsed: Parsed | None) -> bool:
    return parsed is None or (parsed.ok and parsed.value is None)


def same_value(a: Parsed | None, b: Parsed | None) -> bool:
    def key(parsed: Parsed | None):
        if _empty(parsed):
            return True, None
        return (True, parsed.value) if parsed.ok else (False, parsed.text)

    return key(a) == key(b)


def _canonical(value: str | Decimal | date) -> str:
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return value.isoformat() if isinstance(value, date) else value


def _digits_swapped(old: str | Decimal | date, new: str | Decimal | date) -> bool:
    a = "".join(c for c in _canonical(old) if c.isdigit())
    b = "".join(c for c in _canonical(new) if c.isdigit())
    if len(a) != len(b) or len(a) < 2:
        return False
    differ = [i for i in range(len(a)) if a[i] != b[i]]
    return len(differ) == 2 and differ[1] == differ[0] + 1 and a[differ[0]] == b[differ[1]] and a[differ[1]] == b[differ[0]]


def fix_kind(field: str, before: dict[str, Parsed], after: dict[str, Parsed]) -> tuple[str, str | None]:
    """The first rule that matches wins; the caller guarantees before[field] and after[field] differ."""
    old, new = before.get(field), after.get(field)
    old_value = old.value if old and old.ok else None
    new_value = new.value if new and new.ok else None
    if old_value is not None:
        for other in sorted(f for f, t in FIELD_TYPES.items() if t == FIELD_TYPES[field] and f != field):
            held = after.get(other)
            if held and held.ok and held.value == old_value and not same_value(before.get(other), held):
                return "moved_column", other
    if isinstance(old_value, Decimal) and isinstance(new_value, Decimal) and old_value and new_value:
        if new_value / old_value in SCALES or old_value / new_value in SCALES:
            return "scaled_power_of_10", format((new_value / old_value).normalize(), "f")
    if old_value is not None and new_value is not None and _digits_swapped(old_value, new_value):
        return "digits_swapped", None
    if (isinstance(old_value, date) and isinstance(new_value, date) and old_value != new_value
            and old_value.year == new_value.year and old_value.day == new_value.month
            and new_value.day == old_value.month):
        return "day_month_swapped", None
    return "other", None


def apply_fix(kind: str, detail: str | None, current: Parsed | None) -> str | None:
    """The text a known fix would give for another row, or None when it does not apply."""
    value = current.value if current and current.ok else None
    if kind == "scaled_power_of_10" and isinstance(value, Decimal):
        return amount_text(value * Decimal(detail))
    if kind == "day_month_swapped" and isinstance(value, date):
        try:
            return date(value.year, value.day, value.month).isoformat()
        except ValueError:
            return None
    return None


def note_reason(text: str | None) -> str | None:
    if not text:
        return None
    matches = list(REASON_MARKER.finditer(text))
    if not matches:
        return None
    return text[matches[-1].end():].strip()[:REASON_MAX] or None


@dataclass(frozen=True)
class Correction:
    employee_id: str
    field: str | None  # None: an outcome for the whole row (a kept or removed row)
    check: str  # the check that flagged the cell, or NO_CHECK outside the highlights
    outcome: str  # "fixed", "kept" or "removed"
    fix_kind: str | None = None
    detail: str | None = None  # moved_column: the field; scaled_power_of_10: the factor
    original: str = ""  # Parsed.text in the earlier round
    new: str = ""  # Parsed.text in the later round
    reason: str | None = None
    id: str | None = None  # set when stored


def _first_rows(snapshot: Snapshot) -> dict[str, FileRow]:
    """The first row of each employee ID with a good value, as snapshot.compare picks it."""
    first: dict[str, FileRow] = {}
    for file_row in snapshot.rows:
        key = file_row.values.get("employee_id")
        if key is not None and key.ok and key.value is not None:
            first.setdefault(key.value, file_row)
    return first


def _fixed(employee_id: str, field: str, check: str, old: FileRow, new: FileRow) -> Correction:
    kind, detail = fix_kind(field, old.values, new.values)
    original = old.values[field].text if field in old.values else ""
    return Correction(employee_id, field, check, "fixed", kind, detail, original, new.values[field].text)


def _stronger(current: str | None, check: str) -> str:
    return check if current is None else min(current, check, key=lambda c: (SEVERITY_ORDER[SEVERITY[c]], c))


def compare_rounds(
    before: Snapshot, findings: list[Finding], after: Snapshot, notes: dict[tuple[int, int], str], derived: bool
) -> list[Correction]:
    """What the user did with each flagged cell between two rounds (R5). `findings` are those of `before`."""
    old_rows, new_rows = _first_rows(before), _first_rows(after)
    ordered = sorted(findings, key=lambda f: (SEVERITY_ORDER[f.severity], f.check))
    # Step 2 and 3: the strongest finding owns a cell. duplicate_row has no cell to fix.
    cells: dict[tuple[str, str | None], str] = {}
    column_checks: dict[str, str] = {}
    for f in ordered:
        if f.level == "row" and f.employee_id and f.check != "duplicate_row":
            cells.setdefault((f.employee_id, f.field), f.check)
        elif f.level == "column" and f.field:
            column_checks.setdefault(f.field, f.check)

    found: dict[tuple[str, str | None], Correction] = {}
    removed: dict[str, str] = {}  # employee ID to the strongest check among the cells of a deleted row
    for (employee_id, field), check in cells.items():
        new_row = new_rows.get(employee_id)
        if field is None:  # step 5
            if new_row is not None:
                reason = note_reason(notes.get((new_row.row, after.columns["employee_id"])))
                found[(employee_id, None)] = Correction(employee_id, None, check, "kept", reason=reason)
            elif check != "possible_leaver" or derived:
                removed[employee_id] = _stronger(removed.get(employee_id), check)
        elif new_row is None:  # step 4
            removed[employee_id] = _stronger(removed.get(employee_id), check)
        elif field in after.columns:
            old_row = old_rows.get(employee_id)
            old, new = old_row.values.get(field) if old_row else None, new_row.values[field]
            if old_row and not same_value(old, new):
                found[(employee_id, field)] = _fixed(employee_id, field, check, old_row, new_row)
            else:
                reason = note_reason(notes.get((new_row.row, after.columns[field])))
                found[(employee_id, field)] = Correction(
                    employee_id, field, check, "kept", original=old.text if old else "", new=new.text, reason=reason)

    for employee_id, check in removed.items():  # one whole-row correction per deleted employee
        found[(employee_id, None)] = Correction(employee_id, None, check, "removed")

    # Steps 6 and 7: a changed cell that no finding points at. Column issues name their check; the rest get NO_CHECK.
    shared = sorted((before.columns.keys() & after.columns.keys()) - {"employee_id"})
    for employee_id in old_rows.keys() & new_rows.keys():
        for field in shared:
            if (employee_id, field) in cells:
                continue
            old_row, new_row = old_rows[employee_id], new_rows[employee_id]
            if not same_value(old_row.values.get(field), new_row.values.get(field)):
                check = column_checks.get(field, NO_CHECK)
                found[(employee_id, field)] = _fixed(employee_id, field, check, old_row, new_row)
    return sorted(found.values(), key=_order)


def _order(correction: Correction) -> tuple[str, bool, str]:
    """By employee, the whole-row outcome first, then by field."""
    return correction.employee_id, correction.field is not None, correction.field or ""


def confirmed_leavers(possible: list[str], confirmed: list[str], after: Snapshot, derived: bool) -> list[str]:
    """An ID missing from the edited copy confirms a possible leaver; a file that is not the copy confirms nothing."""
    leavers = set(confirmed) | (set(possible) if derived else set())
    return sorted(leavers - _first_rows(after).keys())


def store_corrections(
    conn: psycopg.Connection, cipher: Fernet, client_id: str, upload_id: UUID, round_no: int, mapping: SavedMapping,
    corrections: list[Correction],
) -> list[Correction]:
    """Inserts one row per correction of the round under `mapping`, and returns the corrections with their ids."""
    stored = [replace(c, id=str(uuid4())) for c in corrections]
    with conn.cursor() as cur:
        cur.executemany(
            "insert into app.corrections (correction_id, upload_id, round, client_id, mapping_id, mapping_version,"
            " employee_id, field, flagged_by_check, outcome, fix_kind, payload)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [
                (
                    c.id, upload_id, round_no, client_id, mapping.mapping_id, mapping.version, c.employee_id, c.field,
                    c.check, c.outcome, c.fix_kind,
                    seal_json(cipher, {"original": c.original, "new": c.new, "reason": c.reason, "detail": c.detail}),
                )
                for c in stored
            ],
        )
    return stored


def round_corrections(
    conn: psycopg.Connection, cipher: Fernet, upload_id: UUID, round_no: int, mapping_id: UUID, mapping_version: int
) -> list[Correction]:
    """The corrections of the round under one mapping version, sorted as compare_rounds sorts them."""
    rows = conn.execute(
        "select correction_id, employee_id, field, flagged_by_check, outcome, fix_kind, payload from app.corrections"
        " where upload_id = %s and round = %s and mapping_id = %s and mapping_version = %s",
        (upload_id, round_no, mapping_id, mapping_version),
    ).fetchall()
    return sorted(
        (
            Correction(employee_id, field, check, outcome, kind, id=str(correction_id), **open_json(cipher, payload))
            for correction_id, employee_id, field, check, outcome, kind, payload in rows
        ),
        key=_order,
    )


@dataclass(frozen=True)
class PastFix:
    period: date
    field: str
    check: str
    kind: str
    detail: str | None


def past_fixes(conn: psycopg.Connection, cipher: Fernet, client_id: str, upload_id: UUID, round_no: int) -> list[PastFix]:
    """The client's earlier fixes that had a check, newest first. Only each round's latest mapping counts (a
    re-map replaces its corrections), and the round being checked is left out: the job holds those in memory."""
    rows = conn.execute(
        "select u.period, c.field, c.flagged_by_check, c.fix_kind, c.payload from app.corrections c"
        " join app.uploads u on u.upload_id = c.upload_id and u.client_id = c.client_id"
        " where c.client_id = %s and c.outcome = 'fixed' and c.field is not null and c.flagged_by_check <> %s"
        " and not (c.upload_id = %s and c.round = %s)"
        " and (c.mapping_id, c.mapping_version) = (select r.mapping_id, r.mapping_version from app.round_checks r"
        "   where r.upload_id = c.upload_id and r.round = c.round order by r.created_at desc limit 1)"
        " order by u.period desc, c.created_at desc",
        (client_id, NO_CHECK, upload_id, round_no),
    ).fetchall()
    return [PastFix(period, field, check, kind, open_json(cipher, payload)["detail"])
            for period, field, check, kind, payload in rows]


def with_suggestions(findings: list[Finding], snapshot: Snapshot, fixes: list[PastFix]) -> list[Finding]:
    """Attaches the newest fix of the same field and check to each row finding. It never changes a value."""
    cells = {file_row.row: file_row for file_row in snapshot.rows}
    result = []
    for finding in findings:
        file_row = cells.get(finding.row) if finding.level == "row" and finding.field else None
        fix = next((x for x in fixes if x.field == finding.field and x.check == finding.check), None)
        if file_row is None or fix is None:
            result.append(finding)
            continue
        value = apply_fix(fix.kind, fix.detail, file_row.values.get(finding.field))
        suggestion = {"kind": fix.kind, "period": fix.period.isoformat()}
        suggestion |= {k: v for k, v in (("detail", fix.detail), ("value", value)) if v is not None}
        result.append(replace(finding, suggestion=suggestion))
    return result
