"""The sign-off (design 7.5): the gate, the sign-off screen, the change-set and the next approved cycle."""
from calendar import monthrange
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import date
from uuid import UUID

import psycopg

from payrollpilot import telemetry
from payrollpilot.checking import round_findings, round_snapshot
from payrollpilot.checks import Finding
from payrollpilot.corrections import NO_CHECK, Correction, round_corrections
from payrollpilot.crypto import client_cipher, open_json, seal_json
from payrollpilot.fields import FIELDS, STANDING, THIS_CYCLE
from payrollpilot.snapshot import Baseline, Comparison, Snapshot, approved_cycles, baseline_from, compare
from payrollpilot.uploads import (
    latest_approved_period, latest_round, latest_status, lock_round, lock_upload, record_status, round_mapping,
)
from payrollpilot.values import Parsed, stored_text

EVENT_TYPES = ("change", "payment", "joiner", "leaver")  # the order of one employee's events
JOINER_FIELDS = frozenset(FIELDS) - THIS_CYCLE - {"employee_id"}


class SignOffRefused(Exception):
    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass(frozen=True)
class SignOffScreen:
    round: int
    mapping_version: int | None  # the version of the findings shown; None before the checks
    refusals: list[str]
    warnings: list[Finding]
    headers: dict[str, str]  # field to the header text of the latest round's file
    kept: list[Correction]  # the latest round
    outside: list[tuple[int, Correction]]  # changes outside the highlights: the round and the correction
    leavers: list[str]  # confirmed


def refusals(
    conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int, mapping_version: int | None
) -> list[str]:
    """Every reason why the round cannot be signed off (R13). A round without findings has no mapping version."""
    status = latest_status(conn, upload_id, round_no)
    mapping = round_mapping(conn, client_cipher(conn, client_id), upload_id, round_no)
    stored = round_findings(conn, client_id, upload_id, round_no)
    period = _period(conn, upload_id)
    approved = latest_approved_period(conn, client_id)
    last_before = conn.execute(
        "select max(period) from app.approved_cycle_rows where client_id = %s and period < %s", (client_id, period)
    ).fetchone()[0]
    # A signed month closes every month before it, so the payments of an open earlier upload would be lost.
    earlier = conn.execute(
        "select distinct u.period from app.uploads u where u.client_id = %s and u.period > %s and u.period < %s"
        " and not exists (select 1 from app.sign_offs s where s.upload_id = u.upload_id) order by u.period",
        (client_id, approved or date.min, period),
    ).fetchall()
    open_counts = Counter(f.severity for f in stored.findings) if stored else Counter()
    reasons = []
    if round_no != latest_round(conn, upload_id):
        reasons.append(f"Round {round_no} is not the latest round.")
    if status != "in_review":
        reasons.append(f"The round is {status or 'missing'}, not in review.")
    if mapping_version is not None and (mapping is None or mapping_version != mapping.version):
        reasons.append(f"Mapping version {mapping_version} is not the latest. Read the sign-off screen again.")
    if open_counts["blocking"]:
        reasons.append(f"Blocking findings are open: {open_counts['blocking']}.")
    if open_counts["awaiting_approval"]:
        reasons.append(f"Critical changes wait for a second approval: {open_counts['awaiting_approval']}.")
    if approved is not None and approved >= period:
        reasons.append(f"The period {period:%Y-%m} is at or before the last approved cycle, {approved:%Y-%m}.")
    if earlier:
        periods = ", ".join(f"{p:%Y-%m}" for (p,) in earlier)
        reasons.append(f"Earlier periods are still open: {periods}. Sign them off first.")
    if stored and stored.baseline_period != last_before:
        reasons.append("The last approved cycle changed after the checks. Upload the file again as a new round.")
    if last_before is None:  # onboarding loads the first cycle from TMF's final files (design 6.7)
        reasons.append("The client has no approved cycle to compare with.")
    return reasons


def sign_off_screen(conn: psycopg.Connection, client_id: str, upload_id: UUID) -> SignOffScreen:
    round_no = latest_round(conn, upload_id)
    stored = round_findings(conn, client_id, upload_id, round_no)
    # The version of the findings on the screen, not the latest one: after a re-map the user must read it again.
    version = stored.mapping_version if stored else None
    corrections = {n: _corrections(conn, client_id, upload_id, n) for n in range(1, round_no + 1)}
    return SignOffScreen(
        round_no, version, refusals(conn, client_id, upload_id, round_no, version),
        _warnings(stored.findings) if stored else [], stored.headers if stored else {}, _kept(corrections[round_no]),
        [(n, c) for n, of_round in corrections.items() for c in of_round if c.check == NO_CHECK],
        stored.confirmed_leavers if stored else [],
    )


def change_set(snapshot: Snapshot, baseline: Baseline, confirmed: list[str], period: date) -> list[dict]:
    """The events for the payroll engine (R14). `confirmed` holds the baseline employees who left."""
    comparison = _compare_staying(snapshot, baseline, confirmed)
    file_rows = comparison.known | comparison.joiners
    first_day = period.isoformat()
    # The row's date says from when a change applies (fields.py). A this-cycle amount is paid this cycle, so a payment
    # never takes it: a full snapshot can repeat the date of an old change.
    effective = {
        i: _texts(r.values, {"effective_date"}).get("effective_date", first_day) for i, r in file_rows.items()
    }
    last_day = period.replace(day=monthrange(period.year, period.month)[1]).isoformat()
    events = [
        {"type": "change", "employee_id": c.employee_id, "field": c.field, "old": stored_text(c.old),
         "new": stored_text(c.new), "effective_date": effective[c.employee_id]}
        for c in comparison.changes
    ] + [
        {"type": "payment", "employee_id": i, "field": field, "amount": amount, "effective_date": first_day}
        for i, file_row in file_rows.items() for field, amount in _texts(file_row.values, THIS_CYCLE).items()
    ] + [
        {"type": "joiner", "employee_id": i, "values": _texts(file_row.values, JOINER_FIELDS),
         "effective_date": effective[i]}
        for i, file_row in comparison.joiners.items()
    ] + [
        {"type": "leaver", "employee_id": i, "end_date": last_day, "end_date_assumed": True} for i in confirmed
    ]
    return sorted(events, key=lambda e: (e["employee_id"], EVENT_TYPES.index(e["type"]), e.get("field", "")))


def next_cycle(snapshot: Snapshot, baseline: Baseline, confirmed: list[str]) -> list[dict[str, str]]:
    """The rows of the approved cycle that this round makes: the baseline of the next month (R14)."""
    comparison = _compare_staying(snapshot, baseline, confirmed)
    file_rows = comparison.known | comparison.joiners
    cycle = []
    for employee_id in sorted(file_rows.keys() | set(comparison.possible_leavers)):
        last = _texts(baseline.employees.get(employee_id, {}), STANDING)
        new = _texts(file_rows[employee_id].values, STANDING | THIS_CYCLE) if employee_id in file_rows else {}
        cycle.append({"employee_id": employee_id} | last | new)
    return cycle


def sign_off(
    conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int, mapping_version: int, user: str
) -> dict:
    """Signs the round off: stores the change-set and the next approved cycle, and closes the upload."""
    # Two uploads of one client can have the same period, so the gate and the writes of one client run one at a time.
    conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"sign-off:{client_id}",))
    lock_upload(conn, upload_id)
    lock_round(conn, upload_id, round_no)
    reasons = refusals(conn, client_id, upload_id, round_no, mapping_version)
    if reasons:
        raise SignOffRefused(reasons)
    cipher = client_cipher(conn, client_id)
    stored = round_findings(conn, client_id, upload_id, round_no)
    snapshot, _ = round_snapshot(conn, cipher, upload_id, round_no, (stored.mapping_id, stored.mapping_version))
    period = _period(conn, upload_id)
    baseline = baseline_from(approved_cycles(conn, cipher, client_id, period))
    open_warnings = len(_warnings(stored.findings))
    kept_values = len(_kept(_corrections(conn, client_id, upload_id, round_no)))
    events = change_set(snapshot, baseline, stored.confirmed_leavers, period)
    conn.execute(
        "insert into app.sign_offs (upload_id, round, client_id, mapping_id, mapping_version, signed_by, open_warnings,"
        " kept_values, change_set) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            upload_id, round_no, client_id, stored.mapping_id, stored.mapping_version, user, open_warnings, kept_values,
            seal_json(cipher, {"period": f"{period:%Y-%m}", "round": round_no, "events": events}),
        ),
    )
    with conn.cursor() as cur:
        cur.executemany(
            "insert into app.approved_cycle_rows (client_id, period, employee_id, payload) values (%s, %s, %s, %s)",
            [
                (client_id, period, row["employee_id"], seal_json(cipher, row))
                for row in next_cycle(snapshot, baseline, stored.confirmed_leavers)
            ],
        )
    record_status(conn, client_id, upload_id, round_no, "signed_off")
    telemetry.SIGNOFF_ROUNDS.record(round_no)
    return {"round": round_no, "status": "signed_off", "open_warnings": open_warnings, "kept_values": kept_values}


def stored_change_set(conn: psycopg.Connection, client_id: str, upload_id: UUID) -> dict | None:
    """The period, the round and the events of the signed round, with the user who signed; None before the sign-off."""
    row = conn.execute("select signed_by, change_set from app.sign_offs where upload_id = %s", (upload_id,)).fetchone()
    if row is None:
        return None
    return open_json(client_cipher(conn, client_id), row[1]) | {"signed_by": row[0]}


def _compare_staying(snapshot: Snapshot, baseline: Baseline, confirmed: list[str]) -> Comparison:
    """The comparison with the employees who did not leave."""
    staying = {i: values for i, values in baseline.employees.items() if i not in confirmed}
    return compare(snapshot, replace(baseline, employees=staying))


def _texts(values: dict[str, Parsed], fields: Collection[str]) -> dict[str, str]:
    """The filled values of these fields in the stored form."""
    return {f: text for f, v in values.items() if f in fields and (text := stored_text(v)) is not None}


def _period(conn: psycopg.Connection, upload_id: UUID) -> date:
    return conn.execute("select period from app.uploads where upload_id = %s", (upload_id,)).fetchone()[0]


def _corrections(conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int) -> list[Correction]:
    """The corrections of the round under the mapping version of its latest findings; none before the checks."""
    stored = round_findings(conn, client_id, upload_id, round_no)
    if stored is None:
        return []
    cipher = client_cipher(conn, client_id)
    return round_corrections(conn, cipher, upload_id, round_no, stored.mapping_id, stored.mapping_version)


def _warnings(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.severity == "warning"]


def _kept(corrections: list[Correction]) -> list[Correction]:
    return [c for c in corrections if c.outcome == "kept"]
