"""The check job: reads a mapped round, runs the checks and stores the findings (design 7)."""

import logging
from collections import Counter
from dataclasses import asdict, dataclass
from uuid import UUID, uuid4

import psycopg

from payrollpilot.checks import Finding, run_checks
from payrollpilot.crypto import client_cipher, open_json, seal_json
from payrollpilot.db import client_transaction
from payrollpilot.rules import active_rules
from payrollpilot.snapshot import approved_cycles, baseline_from, read_snapshot
from payrollpilot.uploads import client_of_upload, latest_status, lock_round, record_status, round_match, round_rows

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RoundFindings:
    mapping_id: UUID
    mapping_version: int
    findings: list[Finding]  # each with an id
    headers: dict[str, str]  # field to the file's header text


def check_round(upload_id: UUID, round_no: int) -> None:
    """The check job for one round. Safe to run twice: a round that left `checking` is left alone."""
    client_id = client_of_upload(upload_id)
    if client_id is None:
        logger.warning("checks skipped: unknown upload_id=%s", upload_id)
        return
    try:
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
    return RoundFindings(mapping_id, mapping_version, [Finding(**f) for f in data["findings"]], data["headers"])


def _check(client_id: str, upload_id: UUID, round_no: int) -> None:
    with client_transaction(client_id) as conn:
        lock_round(conn, upload_id, round_no)
        if latest_status(conn, upload_id, round_no) != "checking":
            return  # a repeated delivery, or a round that already has its findings
        cipher = client_cipher(conn, client_id)
        match = round_match(conn, upload_id, round_no)
        mapping_id, mapping_version, mapping_payload = conn.execute(
            "select m.mapping_id, m.mapping_version, v.payload from app.round_mappings m"
            " join app.mapping_versions v on v.mapping_id = m.mapping_id and v.version = m.mapping_version"
            " and v.client_id = m.client_id where m.upload_id = %s and m.round = %s",
            (upload_id, round_no),
        ).fetchone()
        period = conn.execute("select period from app.uploads where upload_id = %s", (upload_id,)).fetchone()[0]
        country = conn.execute("select country from app.clients where id = %s", (client_id,)).fetchone()[0]
        snapshot = read_snapshot(
            round_rows(conn, cipher, upload_id, round_no), match.header_row,
            open_json(cipher, mapping_payload)["columns"], match.profiles,
        )
        baseline = baseline_from(approved_cycles(conn, cipher, client_id, period))
        found = [
            Finding(**(asdict(f) | {"id": str(uuid4())}))
            for f in run_checks(snapshot, baseline, active_rules(conn, country, period, client_id))
        ]
        conn.execute(
            "insert into app.round_checks (upload_id, round, client_id, mapping_id, mapping_version, payload)"
            " values (%s, %s, %s, %s, %s, %s) on conflict do nothing",
            (
                upload_id, round_no, client_id, mapping_id, mapping_version,
                seal_json(cipher, {"findings": [asdict(f) for f in found], "headers": snapshot.headers}),
            ),
        )
        record_status(conn, client_id, upload_id, round_no, "in_review")
        counts = Counter(f.severity for f in found)
        logger.info(
            "checks upload_id=%s round=%s mapping_version=%s blocking=%s awaiting_approval=%s warning=%s",
            upload_id, round_no, mapping_version, counts["blocking"], counts["awaiting_approval"], counts["warning"],
        )
