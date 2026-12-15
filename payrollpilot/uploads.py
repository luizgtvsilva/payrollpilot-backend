"""Uploads: storage, the matching job, the confirmation and the header-row choice (design 6.2, 6.5)."""

import logging
import os
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import psycopg
from cryptography.fernet import Fernet

from payrollpilot import telemetry
from payrollpilot.crypto import client_cipher, open_json, seal_json
from payrollpilot.db import app_connect, client_transaction
from payrollpilot.checks import in_band, median
from payrollpilot.fields import DESCRIPTIONS, IGNORE, REQUIRED, STANDING_NUMERIC, TARGETS
from payrollpilot.gateway import ModelCall, column_profiles, data_rows, resolve_with_model
from payrollpilot.masking import ColumnProfile
from payrollpilot.matching import (
    HEADER_SEARCH_ROWS, Cell, Proposal, SavedMapping, decide_tier, find_header_row, fingerprint_entries,
    has_header_text, is_strong, missing_columns, propose,
)
from payrollpilot.snapshot import Stats, approved_cycles, baseline_from, value_stats
from payrollpilot.tables import UnreadableFile, read_rows
from payrollpilot.values import amount_text, parse

logger = logging.getLogger(__name__)

ALL_TARGETS = {target: DESCRIPTIONS[target] for target in TARGETS}
MATCHABLE = ("received", "header_row_chosen")  # the statuses in which the job may match a round


@dataclass(frozen=True)
class RoundMatch:
    tier: str
    header_row: int
    mapping_id: UUID | None
    mapping_version: int | None
    proposals: list[Proposal]
    missing: dict[str, str]  # close tier: entries of the saved mapping that the file no longer has
    profiles: dict[str, dict]  # entry -> ColumnProfile as a dict
    column_stats: dict[str, Stats]  # entry -> stats of its parsed values, number columns only


@dataclass(frozen=True)
class PendingMatch:
    """What transaction 1 of the job hands to the model call and to transaction 2."""
    country: str
    rows: list[list[Cell]]
    header_row: int
    tier: str
    mapping: SavedMapping | None
    proposals: list[Proposal]
    missing: dict[str, str]
    profiles: dict[str, ColumnProfile]
    column_stats: dict[str, Stats]  # entry -> stats of its parsed values, number columns only
    history_medians: dict[str, Decimal]  # standing numeric field -> median of its approved history


class MappingRejected(Exception):
    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class RoundStateConflict(Exception):
    def __init__(self, status: str | None):
        super().__init__(f"upload is {status}")
        self.status = status


class StaleRound(Exception):
    def __init__(self, round_no: int):
        super().__init__(f"round {round_no} is not the latest round")
        self.round_no = round_no


class PeriodApproved(Exception):
    def __init__(self, period: date, latest: date):
        super().__init__(f"period {period:%Y-%m} is at or before {latest:%Y-%m}")
        self.period = period
        self.latest = latest


def latest_approved_period(conn: psycopg.Connection, client_id: str) -> date | None:
    return conn.execute(
        "select max(period) from app.approved_cycle_rows where client_id = %s", (client_id,)
    ).fetchone()[0]


def _require_open_period(conn: psycopg.Connection, client_id: str, period: date) -> None:
    latest = latest_approved_period(conn, client_id)
    if latest is not None and period <= latest:
        raise PeriodApproved(period, latest)


def create_upload(
    conn: psycopg.Connection, client_id: str, period: date, user: str, file_format: str, sheet: str | None, data: bytes
) -> UUID:
    """Stores round 1 of a new upload, with the file and the sheet name encrypted with the client's key."""
    _require_open_period(conn, client_id, period)
    cipher = client_cipher(conn, client_id)
    upload_id = uuid4()
    conn.execute("insert into app.upload_clients (upload_id, client_id) values (%s, %s)", (upload_id, client_id))
    conn.execute(
        "insert into app.uploads (upload_id, client_id, period, uploaded_by) values (%s, %s, %s, %s)",
        (upload_id, client_id, period, user),
    )
    conn.execute(
        "insert into app.upload_rounds (upload_id, round, client_id, file_format, sheet, file, uploaded_by)"
        " values (%s, 1, %s, %s, %s, %s, %s)",
        (upload_id, client_id, file_format, cipher.encrypt(sheet.encode()) if sheet else None, cipher.encrypt(data), user),
    )
    record_status(conn, client_id, upload_id, 1, "received")
    return upload_id


def add_round(
    conn: psycopg.Connection, client_id: str, upload_id: UUID, user: str, file_format: str, sheet: str | None, data: bytes
) -> int:
    """Stores the next round of an upload, encrypted as round 1 is, and records it as received."""
    lock_upload(conn, upload_id)
    latest = latest_round(conn, upload_id)
    if latest_status(conn, upload_id, latest) == "signed_off":
        raise RoundStateConflict("signed_off")
    # Another upload can close the period: this one can never be signed then, so it takes no more files.
    period = conn.execute("select period from app.uploads where upload_id = %s", (upload_id,)).fetchone()[0]
    _require_open_period(conn, client_id, period)
    cipher = client_cipher(conn, client_id)
    round_no = latest + 1
    conn.execute(
        "insert into app.upload_rounds (upload_id, round, client_id, file_format, sheet, file, uploaded_by)"
        " values (%s, %s, %s, %s, %s, %s, %s)",
        (
            upload_id, round_no, client_id, file_format, cipher.encrypt(sheet.encode()) if sheet else None,
            cipher.encrypt(data), user,
        ),
    )
    record_status(conn, client_id, upload_id, round_no, "received")
    return round_no


def latest_round(conn: psycopg.Connection, upload_id: UUID) -> int:
    return conn.execute("select max(round) from app.upload_rounds where upload_id = %s", (upload_id,)).fetchone()[0]


def client_of_upload(upload_id: UUID) -> str | None:
    """The upload's client, from the directory. Runs before any client context exists."""
    with app_connect() as conn:
        row = conn.execute("select client_id from app.upload_clients where upload_id = %s", (upload_id,)).fetchone()
    return row[0] if row else None


def latest_status(conn: psycopg.Connection, upload_id: UUID, round_no: int) -> str | None:
    row = conn.execute(
        "select status from app.upload_events where upload_id = %s and round = %s order by created_at desc limit 1",
        (upload_id, round_no),
    ).fetchone()
    return row[0] if row else None


def record_status(conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int, status: str) -> None:
    seconds = None
    if status in telemetry.USER_STATUSES:
        # The database clock on both ends: the events are written by the API and by the worker (R7).
        received, earlier, now = conn.execute(
            "select min(created_at) filter (where status = 'received'),"
            " count(*) filter (where status = any(%s)), clock_timestamp()"
            " from app.upload_events where upload_id = %s and round = %s",
            (list(telemetry.USER_STATUSES), upload_id, round_no),
        ).fetchone()
        if earlier == 0 and received is not None:
            seconds = (now - received).total_seconds()
    conn.execute(
        "insert into app.upload_events (upload_id, round, client_id, status) values (%s, %s, %s, %s)",
        (upload_id, round_no, client_id, status),
    )
    # ponytail: counted before the commit, so a rolled-back transaction still counts; fine for dashboard rates.
    telemetry.UPLOAD_STATUS.add(1, {"payrollpilot.status": status})
    if seconds is not None:
        telemetry.TIME_TO_USER.record(seconds, {"payrollpilot.status": status})


def match_round(upload_id: UUID, round_no: int) -> None:
    """The matching job: header row, fingerprint, tier and proposals for one round. Safe to run twice."""
    client_id = client_of_upload(upload_id)
    if client_id is None:
        logger.warning("matching skipped: unknown upload_id=%s", upload_id)
        return
    with telemetry.span("match_round", {
        "payrollpilot.upload_id": str(upload_id), "payrollpilot.round": round_no, "payrollpilot.client_id": client_id,
    }):
        pending = _match_with_code(client_id, upload_id, round_no)
        if pending is None:
            return
        # No transaction and no round lock here: a model call takes seconds (plan 2, carried note).
        call = resolve_with_model(
            model=os.environ.get("OPENROUTER_FAST_MODEL", ""), country=pending.country, rows=pending.rows,
            header_row=pending.header_row, proposals=pending.proposals, targets=ALL_TARGETS,
            previous=pending.mapping.columns if pending.tier == "close" else None,
        )
        _store_model_match(client_id, upload_id, round_no, pending, call)


def round_match(conn: psycopg.Connection, upload_id: UUID, round_no: int) -> RoundMatch | None:
    """The stored match of a round. The client comes from the row, which only its own client context can see."""
    row = conn.execute(
        "select client_id, tier, mapping_id, mapping_version, payload from app.round_matches"
        " where upload_id = %s and round = %s",
        (upload_id, round_no),
    ).fetchone()
    if row is None:
        return None
    client_id, tier, mapping_id, mapping_version, payload = row
    data = open_json(client_cipher(conn, client_id), payload)
    return RoundMatch(
        tier, data["header_row"], mapping_id, mapping_version,
        [Proposal(**proposal) for proposal in data["proposals"]], data["missing"], data["profiles"],
        {
            entry: Stats(s["count"], Decimal(s["median"]), Decimal(s["min"]), Decimal(s["max"]))
            for entry, s in data["column_stats"].items()
        },
    )


def confirm_mapping(
    conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int, user: str, decisions: dict[str, str]
) -> tuple[UUID, int]:
    """Saves the kept columns plus the user's decisions as a new mapping version; the round moves to `checking`."""
    lock_round(conn, upload_id, round_no)
    _require_status(conn, upload_id, round_no, "awaiting_mapping")
    match = round_match(conn, upload_id, round_no)
    columns = {p.entry: p.target for p in match.proposals if not p.needs_confirmation} | decisions
    reasons = _mapping_problems(match.proposals, decisions, columns)
    if reasons:
        raise MappingRejected(reasons)
    if match.tier == "close":
        mapping_id = match.mapping_id
        version = conn.execute(
            "select max(version) + 1 from app.mapping_versions where mapping_id = %s", (mapping_id,)
        ).fetchone()[0]
    else:
        mapping_id, version = uuid4(), 1
    conn.execute(
        "insert into app.mapping_versions (mapping_id, version, client_id, upload_id, round, confirmed_by, payload)"
        " values (%s, %s, %s, %s, %s, %s, %s)",
        (
            mapping_id, version, client_id, upload_id, round_no, user,
            seal_json(client_cipher(conn, client_id), {"header_row": match.header_row, "columns": columns}),
        ),
    )
    _use_mapping(conn, client_id, upload_id, round_no, mapping_id, version)
    record_status(conn, client_id, upload_id, round_no, "checking")
    return mapping_id, version


def remap_round(
    conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int, user: str, decisions: dict[str, str]
) -> tuple[UUID, int]:
    """Saves the next version of the round's mapping with the new targets; the round is checked again (R9)."""
    lock_upload(conn, upload_id)
    lock_round(conn, upload_id, round_no)
    if round_no != latest_round(conn, upload_id):
        raise StaleRound(round_no)
    _require_status(conn, upload_id, round_no, "in_review", "check_failed")
    cipher = client_cipher(conn, client_id)
    current = round_mapping(conn, cipher, upload_id, round_no)
    columns = current.columns | decisions
    reasons = _mapping_problems(round_match(conn, upload_id, round_no).proposals, decisions, columns, every_column=False)
    if reasons:
        raise MappingRejected(reasons)
    if all(current.columns.get(entry) == target for entry, target in decisions.items()):
        raise MappingRejected(["no column changes its target"])
    version = conn.execute(
        "select max(version) + 1 from app.mapping_versions where mapping_id = %s", (current.mapping_id,)
    ).fetchone()[0]
    conn.execute(
        "insert into app.mapping_versions (mapping_id, version, client_id, upload_id, round, confirmed_by, payload)"
        " values (%s, %s, %s, %s, %s, %s, %s)",
        (
            current.mapping_id, version, client_id, upload_id, round_no, user,
            seal_json(cipher, {"header_row": current.header_row, "columns": columns}),
        ),
    )
    _use_mapping(conn, client_id, upload_id, round_no, current.mapping_id, version)
    record_status(conn, client_id, upload_id, round_no, "checking")
    return current.mapping_id, version


def round_mapping(
    conn: psycopg.Connection, cipher: Fernet, upload_id: UUID, round_no: int, version: tuple[UUID, int] | None = None
) -> SavedMapping | None:
    """The round's latest mapping version, or the named (mapping_id, version) of the round, with its columns."""
    rows = conn.execute(
        "select m.mapping_id, m.mapping_version, v.payload from app.round_mappings m"
        " join app.mapping_versions v on v.mapping_id = m.mapping_id and v.version = m.mapping_version"
        " and v.client_id = m.client_id where m.upload_id = %s and m.round = %s order by m.created_at desc",
        (upload_id, round_no),
    ).fetchall()
    row = next((r for r in rows if version is None or (r[0], r[1]) == version), None)
    if row is None:
        return None
    data = open_json(cipher, row[2])
    return SavedMapping(row[0], row[1], data["header_row"], data["columns"])


def choose_header_row(
    conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int, user: str, header_row: int
) -> None:
    """Records the user's header row (decision 41); the matching job runs again with it."""
    lock_round(conn, upload_id, round_no)
    _require_status(conn, upload_id, round_no, "awaiting_header_row")
    rows = round_rows(conn, client_cipher(conn, client_id), upload_id, round_no)
    if not 0 <= header_row < min(HEADER_SEARCH_ROWS, len(rows)):
        raise MappingRejected([f"row {header_row} is not one of the first rows of the file"])
    if not fingerprint_entries(rows[header_row]):
        raise MappingRejected([f"row {header_row} has no header text"])
    conn.execute(
        "insert into app.header_row_choices (upload_id, round, client_id, header_row, chosen_by)"
        " values (%s, %s, %s, %s, %s)",
        (upload_id, round_no, client_id, header_row, user),
    )
    record_status(conn, client_id, upload_id, round_no, "header_row_chosen")


def first_rows(conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int) -> list[list[str]]:
    """The first rows of the round's table as text, for the user who picks the header row."""
    rows = round_rows(conn, client_cipher(conn, client_id), upload_id, round_no)
    return [["" if cell is None else str(cell) for cell in row] for row in rows[:HEADER_SEARCH_ROWS]]


def _match_with_code(client_id: str, upload_id: UUID, round_no: int) -> PendingMatch | None:
    """Transaction 1: everything code decides. It writes the result, unless the model must still answer."""
    with client_transaction(client_id) as conn:
        lock_round(conn, upload_id, round_no)
        if latest_status(conn, upload_id, round_no) not in MATCHABLE:
            return None  # a repeated delivery: the round was already matched
        cipher = client_cipher(conn, client_id)
        try:
            rows = round_rows(conn, cipher, upload_id, round_no)
        except UnreadableFile as error:
            _mark_unreadable(conn, client_id, upload_id, round_no, str(error))
            return None
        saved = _saved_mappings(conn, cipher, client_id)
        chosen = conn.execute(
            "select header_row from app.header_row_choices where upload_id = %s and round = %s", (upload_id, round_no)
        ).fetchone()
        header_row = chosen[0] if chosen else find_header_row(rows, saved)
        if header_row is None:
            if has_header_text(rows):
                record_status(conn, client_id, upload_id, round_no, "awaiting_header_row")
            else:
                _mark_unreadable(conn, client_id, upload_id, round_no, "no row with header text")
            return None
        entries = fingerprint_entries(rows[header_row])
        headers = ["" if cell is None else str(cell) for cell in rows[header_row][: len(entries)]]
        tier, mapping = decide_tier(entries, saved)
        missing = missing_columns(entries, mapping) if tier == "close" else {}
        profiles = column_profiles(data_rows(rows, header_row), entries)
        proposals = [
            replace(p, strong=is_strong(p.target, profiles[p.entry].kind, tier, missing))
            if p.needs_confirmation and p.target else p
            for p in propose(entries, headers, mapping, _header_dictionary(conn, client_id))
        ]
        country = conn.execute("select country from app.clients where id = %s", (client_id,)).fetchone()[0]
        column_stats = _column_stats(data_rows(rows, header_row), entries, profiles)
        period = conn.execute("select period from app.uploads where upload_id = %s", (upload_id,)).fetchone()[0]
        # ponytail: every match decrypts every approved row of the client, also on the exact tier and the
        # dictionary-only path, which never read it. Upgrade: load only on the path that returns `pending`, or keep a per-field median
        # per approved cycle.
        history = baseline_from(approved_cycles(conn, cipher, client_id, period)).history
        history_medians = {f: m for f in STANDING_NUMERIC if (m := median(history.get(f, []))) is not None}
        pending = PendingMatch(
            country, rows, header_row, tier, mapping, proposals, missing, profiles, column_stats, history_medians
        )
        if tier == "exact":
            _insert_match(conn, cipher, client_id, upload_id, round_no, pending)
            _use_mapping(conn, client_id, upload_id, round_no, mapping.mapping_id, mapping.version)
            record_status(conn, client_id, upload_id, round_no, "checking")
            return None
        if all(p.target for p in proposals):
            _insert_match(conn, cipher, client_id, upload_id, round_no, pending)
            record_status(conn, client_id, upload_id, round_no, "awaiting_mapping")
            return None
        return pending


def _column_stats(
    data: list[list[Cell]], entries: list[str], profiles: dict[str, ColumnProfile]
) -> dict[str, Stats]:
    column_stats = {}
    for index, entry in enumerate(entries):
        if profiles[entry].kind != "number":
            continue
        parsed = [parse("money", row[index], profiles[entry].format) for row in data if index < len(row)]
        found = value_stats([p.value for p in parsed if p.ok and p.value is not None])
        if found is not None:
            column_stats[entry] = found
    return column_stats


def _store_model_match(client_id: str, upload_id: UUID, round_no: int, pending: PendingMatch, call: ModelCall) -> None:
    """Transaction 2: stores the call, then the match, unless another delivery of the job matched the round first."""
    with client_transaction(client_id) as conn:
        lock_round(conn, upload_id, round_no)
        cipher = client_cipher(conn, client_id)
        # Before the status check, so a repeated or failed call is still on record.
        conn.execute(
            "insert into app.model_calls (call_id, upload_id, round, client_id, model, outcome, payload)"
            " values (%s, %s, %s, %s, %s, %s, %s)",
            (
                call.call_id, upload_id, round_no, client_id, call.model, call.outcome,
                seal_json(cipher, {
                    "messages": call.messages, "raw": call.raw, "error": call.error, "answers": call.answers,
                    "reasons": call.reasons,
                }),
            ),
        )
        logger.info(
            "model call upload_id=%s round=%s model=%s outcome=%s error=%s columns=%s",
            upload_id, round_no, call.model, call.outcome, call.error, len(call.answers),
        )
        if latest_status(conn, upload_id, round_no) not in MATCHABLE:
            return
        proposals = [_with_answer(proposal, call, pending) for proposal in pending.proposals]
        _insert_match(conn, cipher, client_id, upload_id, round_no, replace(pending, proposals=proposals))
        record_status(conn, client_id, upload_id, round_no, "awaiting_mapping")


def _with_answer(proposal: Proposal, call: ModelCall, pending: PendingMatch) -> Proposal:
    if proposal.entry not in call.answers:
        return proposal
    target, reason = call.answers[proposal.entry], call.reasons.get(proposal.entry)
    if target is None:
        return replace(proposal, reason=reason)
    usual, stats = pending.history_medians.get(target), pending.column_stats.get(proposal.entry)
    found = stats.median if stats else None
    if usual is not None and found is not None and not in_band(found, usual):
        reason = (
            f"The values do not fit this client's history of {target}: "
            f"median {amount_text(found)} against {amount_text(usual)}."
        )
        return replace(proposal, reason=reason)
    strong = is_strong(target, pending.profiles[proposal.entry].kind, pending.tier, pending.missing)
    return replace(proposal, target=target, source="model", reason=reason, strong=strong)


def _insert_match(
    conn: psycopg.Connection, cipher: Fernet, client_id: str, upload_id: UUID, round_no: int, pending: PendingMatch
) -> None:
    mapping = pending.mapping
    conn.execute(
        "insert into app.round_matches (upload_id, round, client_id, tier, mapping_id, mapping_version, payload)"
        " values (%s, %s, %s, %s, %s, %s, %s)",
        (
            upload_id, round_no, client_id, pending.tier,
            mapping.mapping_id if mapping else None, mapping.version if mapping else None,
            seal_json(cipher, {
                "header_row": pending.header_row, "proposals": [asdict(p) for p in pending.proposals],
                "missing": pending.missing,
                "profiles": {entry: asdict(profile) for entry, profile in pending.profiles.items()},
                "column_stats": {
                    entry: {
                        "count": s.count, "median": format(s.median, "f"), "min": format(s.min, "f"),
                        "max": format(s.max, "f"),
                    }
                    for entry, s in pending.column_stats.items()
                },
            }),
        ),
    )
    telemetry.MATCH_TIER.add(1, {"payrollpilot.tier": pending.tier})


def _mark_unreadable(conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int, reason: str) -> None:
    # The reason is our own text or an error type, never a cell value (UnreadableFile).
    logger.warning("unreadable file upload_id=%s round=%s reason=%s", upload_id, round_no, reason)
    record_status(conn, client_id, upload_id, round_no, "unreadable")


def lock_upload(conn: psycopg.Connection, upload_id: UUID) -> None:
    # Serialises the actions that add a round to one upload (the lock order is upload, then round).
    conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(upload_id),))


def lock_round(conn: psycopg.Connection, upload_id: UUID, round_no: int) -> None:
    # Serialises the job and the user's actions on one round. pp_app has no UPDATE right, so no SELECT ... FOR UPDATE.
    conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{upload_id}:{round_no}",))


def _require_status(conn: psycopg.Connection, upload_id: UUID, round_no: int, *allowed: str) -> None:
    status = latest_status(conn, upload_id, round_no)
    if status not in allowed:
        raise RoundStateConflict(status)


def round_file(
    conn: psycopg.Connection, cipher: Fernet, upload_id: UUID, round_no: int
) -> tuple[bytes, str, str | None]:
    """The round's decrypted file, its format and its sheet name."""
    file_format, sheet, file = conn.execute(
        "select file_format, sheet, file from app.upload_rounds where upload_id = %s and round = %s",
        (upload_id, round_no),
    ).fetchone()
    return cipher.decrypt(file), file_format, cipher.decrypt(sheet).decode() if sheet else None


def round_rows(conn: psycopg.Connection, cipher: Fernet, upload_id: UUID, round_no: int) -> list[list[Cell]]:
    return read_rows(*round_file(conn, cipher, upload_id, round_no))


def _saved_mappings(conn: psycopg.Connection, cipher: Fernet, client_id: str) -> list[SavedMapping]:
    """The newest version of each of the client's mappings, newest first."""
    rows = conn.execute(
        "select mapping_id, version, payload from ("
        "  select distinct on (mapping_id) mapping_id, version, payload, created_at from app.mapping_versions"
        "  where client_id = %s order by mapping_id, version desc"
        ") latest order by created_at desc",
        (client_id,),
    ).fetchall()
    mappings = []
    for mapping_id, version, payload in rows:
        data = open_json(cipher, payload)
        mappings.append(SavedMapping(mapping_id, version, data["header_row"], data["columns"]))
    return mappings


def _header_dictionary(conn: psycopg.Connection, client_id: str) -> dict[str, str]:
    return dict(conn.execute(
        "select d.header, d.target from control.header_dictionary d"
        " join app.clients c on c.country = d.country where c.id = %s",
        (client_id,),
    ).fetchall())


def _use_mapping(
    conn: psycopg.Connection, client_id: str, upload_id: UUID, round_no: int, mapping_id: UUID, version: int
) -> None:
    conn.execute(
        "insert into app.round_mappings (upload_id, round, client_id, mapping_id, mapping_version)"
        " values (%s, %s, %s, %s, %s)",
        (upload_id, round_no, client_id, mapping_id, version),
    )


def _mapping_problems(
    proposals: list[Proposal], decisions: dict[str, str], columns: dict[str, str], every_column: bool = True
) -> list[str]:
    entries = {p.entry for p in proposals}
    reasons = [f"'{entry}' is not a column of this file" for entry in decisions if entry not in entries]
    if every_column:
        reasons += [
            f"no decision for column '{p.header}'" for p in proposals if p.needs_confirmation and p.entry not in decisions
        ]
    reasons += [f"'{target}' is not an allowed target" for target in decisions.values() if target not in TARGETS]
    used = Counter(target for entry, target in columns.items() if entry in entries and target != IGNORE)
    reasons += [f"target '{target}' is used by more than one column" for target, count in used.items() if count > 1]
    mapped = set(columns.values())
    reasons += [f"no column is mapped to '{field}'" for field in REQUIRED if field not in mapped]
    return reasons
