"""The check job: reads a mapped round, compares it with the previous round, runs the checks and stores the
corrections and the findings (design 6.6, 7)."""

import logging
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import date
from uuid import UUID, uuid4

import psycopg
from cryptography.fernet import Fernet

from payrollpilot import telemetry
from payrollpilot.checks import Finding, clashing_ids, run_checks, sound_ids
from payrollpilot.corrections import (
    NO_CHECK, PastFix, compare_rounds, confirmed_leavers, past_fixes, store_corrections, with_suggestions,
)
from payrollpilot.crypto import client_cipher, open_json, seal_json
from payrollpilot.db import client_transaction
from payrollpilot.matching import SavedMapping
from payrollpilot.rules import active_rules
from payrollpilot.snapshot import Snapshot, approved_cycles, baseline_from, compare, read_snapshot
from payrollpilot.tables import copy_marker, read_notes
from payrollpilot.uploads import (
    client_of_upload, latest_status, lock_round, record_status, round_file, round_mapping, round_match, round_rows,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RoundFindings:
    mapping_id: UUID
    mapping_version: int
    findings: list[Finding]  # each with an id
    headers: dict[str, str]  # field to the file's header text
    possible_leavers: list[str]  # baseline IDs missing from the file; empty when the IDs are unknown
    confirmed_leavers: list[str]  # possible leavers whose row the user deleted from the copy (R2)
    baseline_period: date | None  # the approved cycle the checks compared with


def check_round(upload_id: UUID, round_no: int) -> None:
    """The check job for one round. Safe to run twice: a round that left `checking` is left alone."""
    client_id = client_of_upload(upload_id)
    if client_id is None:
        logger.warning("checks skipped: unknown upload_id=%s", upload_id)
        return
    try:
        with telemetry.span("check_round", {
            "payrollpilot.upload_id": str(upload_id), "payrollpilot.round": round_no,
            "payrollpilot.client_id": client_id,
        }):
            _check(client_id, upload_id, round_no)
        return
    except Exception as error:  # noqa: BLE001  R15: a round must not stay in `checking` for ever
        # The type only: the message can quote a cell, so it is neither logged nor raised (Celery would log it).
        error_type = type(error).__name__
    logger.error("check failed upload_id=%s round=%s error=%s", upload_id, round_no, error_type)
    # Outside the except block: a failing recovery must not chain the original exception, whose message Celery logs.
    with client_transaction(client_id) as conn:
        lock_round(conn, upload_id, round_no)
        if latest_status(conn, upload_id, round_no) == "checking":
            record_status(conn, client_id, upload_id, round_no, "check_failed")


def round_findings(conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int) -> RoundFindings | None:
    """The latest stored findings of the round, or None before the checks."""
    row = conn.execute(
        "select mapping_id, mapping_version, payload from app.round_checks where upload_id = %s and round = %s"
        " order by created_at desc limit 1",
        (upload_id, round_no),
    ).fetchone()
    if row is None:
        return None
    mapping_id, mapping_version, payload = row
    data = open_json(client_cipher(conn, client_id), payload)
    return RoundFindings(
        mapping_id, mapping_version, [Finding(**f) for f in data["findings"]], data["headers"],
        data["possible_leavers"], data["confirmed_leavers"],
        date.fromisoformat(data["baseline_period"]) if data["baseline_period"] else None,
    )


def round_snapshot(
    conn: psycopg.Connection, cipher: Fernet, upload_id: UUID, round_no: int, version: tuple[UUID, int] | None = None
) -> tuple[Snapshot, SavedMapping]:
    """The round's snapshot under its latest mapping, or under the named (mapping_id, version) of the round."""
    match = round_match(conn, upload_id, round_no)
    mapping = round_mapping(conn, cipher, upload_id, round_no, version)
    rows = round_rows(conn, cipher, upload_id, round_no)
    return read_snapshot(rows, match.header_row, mapping.columns, match.profiles), mapping


def _check(client_id: str, upload_id: UUID, round_no: int) -> None:
    with client_transaction(client_id) as conn:
        lock_round(conn, upload_id, round_no)
        if latest_status(conn, upload_id, round_no) != "checking":
            return  # a repeated delivery, or a round that already has its findings
        cipher = client_cipher(conn, client_id)
        snapshot, mapping = round_snapshot(conn, cipher, upload_id, round_no)
        period = conn.execute("select period from app.uploads where upload_id = %s", (upload_id,)).fetchone()[0]
        country = conn.execute("select country from app.clients where id = %s", (client_id,)).fetchone()[0]
        baseline = baseline_from(approved_cycles(conn, cipher, client_id, period))
        # A round that is unreadable, or whose only check failed, has no findings, so it never hides the round before
        # it (R6). A failed check after a re-map keeps the findings of the earlier mapping version.
        previous = conn.execute(
            "select max(round) from app.round_checks where upload_id = %s and round < %s", (upload_id, round_no)
        ).fetchone()[0]
        corrections, confirmed = [], []
        if previous is not None:
            earlier = round_findings(conn, client_id, upload_id, previous)
            # The cells the highlights were computed on: a re-map of the previous round may not be checked yet.
            before, _ = round_snapshot(
                conn, cipher, upload_id, previous, (earlier.mapping_id, earlier.mapping_version)
            )
            data, file_format, sheet = round_file(conn, cipher, upload_id, round_no)
            derived = file_format == "xlsx" and copy_marker(data) == f"{upload_id}:{previous}"
            # Reasons live only in the copy's notes, so a client's own workbook is never loaded in full mode.
            notes = (
                read_notes(data, sheet, snapshot.rows[-1].row + 1, max(snapshot.columns.values()) + 1)
                if derived and snapshot.rows else {}
            )
            comparison = compare(snapshot, baseline)
            # With a broken ID column every possible leaver is missing from the copy, although nobody deleted a row.
            trusted_copy = derived and sound_ids(snapshot, baseline, comparison)
            # Who may be in the file under a mistyped ID did not leave: they stay in the baseline, so joiner_id_clash
            # can name them.
            clashing = clashing_ids(baseline, comparison)
            corrections = [
                c for c in compare_rounds(before, earlier.findings, snapshot, notes, trusted_copy)
                if c.outcome != "removed" or c.employee_id not in clashing
            ]
            # The baseline can be newer than that of the previous round: who left in a cycle signed since then is not in
            # it, and must not leave a second time.
            confirmed = [
                i for i in confirmed_leavers(
                    earlier.possible_leavers, earlier.confirmed_leavers, snapshot, trusted_copy
                )
                if i in baseline.employees and i not in clashing
            ]
        baseline = replace(baseline, employees={i: v for i, v in baseline.employees.items() if i not in confirmed})
        found = [
            Finding(**(asdict(f) | {"id": str(uuid4())}))
            for f in run_checks(snapshot, baseline, active_rules(conn, country, period, client_id))
        ]
        fixes = [PastFix(period, c.field, c.check, c.fix_kind, c.detail) for c in corrections
                 if c.outcome == "fixed" and c.field and c.check != NO_CHECK] + past_fixes(
            conn, cipher, client_id, upload_id, round_no)
        found = with_suggestions(found, snapshot, fixes)
        # Unknown IDs silence the leaver findings, so no ID counts as a possible leaver either.
        possible = [] if any(f.check == "unknown_ids" for f in found) else compare(snapshot, baseline).possible_leavers
        stored = store_corrections(conn, cipher, client_id, upload_id, round_no, mapping, corrections)
        conn.execute(
            "insert into app.round_checks (upload_id, round, client_id, mapping_id, mapping_version, payload)"
            " values (%s, %s, %s, %s, %s, %s) on conflict do nothing",
            (
                upload_id, round_no, client_id, mapping.mapping_id, mapping.version,
                seal_json(cipher, {
                    "findings": [asdict(f) for f in found], "headers": snapshot.headers,
                    "possible_leavers": possible, "confirmed_leavers": confirmed,
                    "baseline_period": baseline.period.isoformat() if baseline.period else None,
                }),
            ),
        )
        for (check, severity), count in Counter((f.check, f.severity) for f in found).items():
            telemetry.FINDINGS.add(count, {
                "payrollpilot.check": check, "payrollpilot.severity": severity, "payrollpilot.country": country,
            })
        record_status(conn, client_id, upload_id, round_no, "in_review")
        counts = Counter(f.severity for f in found)
        logger.info(
            "checks upload_id=%s round=%s mapping_version=%s blocking=%s awaiting_approval=%s warning=%s"
            " corrections=%s",
            upload_id, round_no, mapping.version, counts["blocking"], counts["awaiting_approval"], counts["warning"],
            len(stored),
        )
