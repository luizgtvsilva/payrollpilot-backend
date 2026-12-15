from collections import Counter
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from psycopg.rows import class_row
from pydantic import BaseModel, Field

from payrollpilot import telemetry
from payrollpilot.checking import round_findings
from payrollpilot.checks import SEVERITY_ORDER, Finding, groups
from payrollpilot.corrections import Correction, round_corrections
from payrollpilot.crypto import client_cipher
from payrollpilot.db import app_connect, client_transaction
from payrollpilot.fields import DESCRIPTIONS, TARGETS
from payrollpilot.messages import message, suggestion_text
from payrollpilot.review_copy import copy_of_round
from payrollpilot.signoff import SignOffRefused, sign_off, sign_off_screen, stored_change_set
from payrollpilot.tables import MAX_UPLOAD_BYTES, UnreadableFile, sheet_names
from payrollpilot.snapshot import Stats, approved_cycles, monthly_history
from payrollpilot.uploads import (
    MappingRejected, PeriodApproved, RoundStateConflict, StaleRound, add_round, choose_header_row, client_of_upload,
    confirm_mapping, create_upload, first_rows, latest_round, latest_status, remap_round, round_mapping, round_match,
)
from payrollpilot.worker import check_round_task, match_round_task

telemetry.setup(telemetry.SERVICE_API)
app = FastAPI(title="PayrollPilot")
FastAPIInstrumentor.instrument_app(app)


class Client(BaseModel):
    id: str
    name: str
    country: str


class UploadStatus(BaseModel):
    upload_id: UUID
    client_id: str
    period: str  # YYYY-MM
    round: int
    status: str | None
    tier: str | None  # None before the round is matched
    findings: dict[str, int] | None  # counts by severity of the latest round; None before the checks


class ValueStatsView(BaseModel):
    count: int
    median: str
    min: str
    max: str


class MonthStatsView(ValueStatsView):
    period: str  # YYYY-MM


class MappingColumn(BaseModel):
    entry: str
    header: str
    target: str | None
    source: str | None  # "saved", "dictionary", "model" or None
    needs_confirmation: bool
    reason: str | None  # the model's short reason
    strong: bool  # pre-select on the screen (design 6.5)
    profile: dict | None  # kind, format, empty share, distinct count, length; never a value
    stats: ValueStatsView | None  # the numbers of a number column; for the authorized user only


class MappingView(BaseModel):
    round: int
    tier: str
    header_row: int
    columns: list[MappingColumn]
    missing: dict[str, str]
    targets: dict[str, str]  # target -> description
    confirmed: dict[str, str] | None  # the round's latest mapping, entry -> target
    history: dict[str, list[MonthStatsView]]  # numeric field -> stats of each approved month


class MappingDecision(BaseModel):
    round: int = Field(ge=1)
    columns: dict[str, str]  # fingerprint entry -> target


class MappingConfirmed(BaseModel):
    mapping_id: UUID
    version: int
    status: str


class FindingItem(BaseModel):
    id: str
    level: str
    row: int | None
    employee_id: str | None
    message: str
    suggestion: str | None


class FindingGroupView(BaseModel):
    check: str
    field: str | None
    severity: str
    direction: str | None
    amount: str | None
    items: list[FindingItem]


class FindingsView(BaseModel):
    round: int
    mapping_version: int
    groups: list[FindingGroupView]


class CorrectionItem(BaseModel):
    id: str
    round: int
    employee_id: str
    field: str | None  # None: the whole row
    header: str | None  # the field's header text in the file of the round that the view shows
    check: str
    outcome: str
    fix_kind: str | None
    original: str
    new: str
    reason: str | None


class CorrectionsView(BaseModel):
    round: int
    mapping_version: int
    items: list[CorrectionItem]


class HeaderRowChoice(BaseModel):
    round: int = Field(ge=1)
    header_row: int = Field(ge=0)


class SignOffView(BaseModel):
    round: int
    mapping_version: int | None  # the version of the findings shown; None before the checks
    can_sign_off: bool
    refusals: list[str]
    open_warnings: list[FindingItem]
    kept: list[CorrectionItem]
    outside: list[CorrectionItem]  # changes outside the highlights, in every round
    leavers: list[str]


class SignOffRequest(BaseModel):
    round: int = Field(ge=1)
    mapping_version: int = Field(ge=1)


class SignedOff(BaseModel):
    round: int
    status: str
    open_warnings: int
    kept_values: int


class ChangeSetView(BaseModel):
    upload_id: UUID
    period: str  # YYYY-MM
    round: int
    signed_by: str
    events: list[dict]


@app.exception_handler(MappingRejected)
def mapping_rejected(request: Request, error: MappingRejected) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": error.reasons})


@app.exception_handler(UnreadableFile)
def unreadable_file(request: Request, error: UnreadableFile) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": f"the file could not be read: {error}"})


@app.exception_handler(RoundStateConflict)
def round_state_conflict(request: Request, error: RoundStateConflict) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": f"upload is {error.status}"})


@app.exception_handler(SignOffRefused)
def sign_off_refused(request: Request, error: SignOffRefused) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": error.reasons})


@app.exception_handler(StaleRound)
def stale_round(request: Request, error: StaleRound) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(error)})


@app.exception_handler(PeriodApproved)
def period_approved(request: Request, error: PeriodApproved) -> JSONResponse:
    detail = f"the period {error.period:%Y-%m} is at or before the last approved cycle, {error.latest:%Y-%m}"
    return JSONResponse(status_code=409, content={"detail": detail})


# POC identity: a trusted header names a seeded user. Production takes the user from TMF's single sign-on.
def current_user(x_user_id: Annotated[str | None, Header()] = None) -> str:
    if x_user_id is not None:
        with app_connect() as conn:
            if conn.execute("select 1 from app.users where id = %s", (x_user_id,)).fetchone():
                return x_user_id
    raise HTTPException(status_code=401, detail="Unknown user")


CurrentUser = Annotated[str, Depends(current_user)]


def has_access(user: str, client_id: str) -> bool:
    with app_connect() as conn:
        return conn.execute(
            "select 1 from app.user_clients where user_id = %s and client_id = %s", (user, client_id)
        ).fetchone() is not None


def require_client_access(client_id: str, user: CurrentUser) -> str:
    # An unknown client also gets 403, so the API does not reveal which clients exist.
    if not has_access(user, client_id):
        raise HTTPException(status_code=403, detail="No access to this client")
    return client_id


def require_upload_access(upload_id: UUID, user: CurrentUser) -> tuple[str, UUID]:
    # An unknown upload also gets 403, the same as an upload of another client.
    client_id = client_of_upload(upload_id)
    if client_id is None or not has_access(user, client_id):
        raise HTTPException(status_code=403, detail="No access to this upload")
    return client_id, upload_id


UploadAccess = Annotated[tuple[str, UUID], Depends(require_upload_access)]


@app.get("/clients")
def list_clients(user: CurrentUser) -> list[Client]:
    with app_connect() as conn, conn.cursor(row_factory=class_row(Client)) as cur:
        return cur.execute(
            "select c.id, c.name, c.country from app.clients c"
            " join app.user_clients uc on uc.client_id = c.id"
            " where uc.user_id = %s order by c.id",
            (user,),
        ).fetchall()


@app.get("/clients/{client_id}")
def get_client(client_id: Annotated[str, Depends(require_client_access)]) -> Client:
    with app_connect() as conn, conn.cursor(row_factory=class_row(Client)) as cur:
        return cur.execute("select id, name, country from app.clients where id = %s", (client_id,)).fetchone()


@app.post("/clients/{client_id}/uploads", status_code=202)
def upload_file(
    client_id: Annotated[str, Depends(require_client_access)],
    user: CurrentUser,
    period: Annotated[str, Form(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")],
    file: UploadFile,
    sheet: Annotated[str | None, Form()] = None,
) -> UploadStatus:
    data, file_format, sheet = _read_upload(file, sheet)
    year, month = (int(part) for part in period.split("-"))
    with client_transaction(client_id) as conn:
        upload_id = create_upload(conn, client_id, date(year, month, 1), user, file_format, sheet, data)
        response = _upload_status(conn, upload_id)
    # Enqueue only after the commit, so the worker finds the upload.
    # ponytail: if the enqueue fails after the commit, the round stays "received"; a later plan adds a sweeper.
    match_round_task.delay(str(upload_id), 1)
    return response


@app.post("/uploads/{upload_id}/rounds", status_code=202)
def upload_round(
    access: UploadAccess, user: CurrentUser, file: UploadFile, sheet: Annotated[str | None, Form()] = None
) -> UploadStatus:
    client_id, upload_id = access
    data, file_format, sheet = _read_upload(file, sheet)
    with client_transaction(client_id) as conn:
        round_no = add_round(conn, client_id, upload_id, user, file_format, sheet, data)
        response = _upload_status(conn, upload_id)
    match_round_task.delay(str(upload_id), round_no)  # after the commit, as for an upload
    return response


@app.get("/uploads/{upload_id}")
def get_upload(access: UploadAccess) -> UploadStatus:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        return _upload_status(conn, upload_id)


@app.get("/uploads/{upload_id}/first-rows")
def get_first_rows(access: UploadAccess) -> dict[str, list[list[str]]]:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        return {"rows": first_rows(conn, client_id, upload_id, latest_round(conn, upload_id))}


@app.post("/uploads/{upload_id}/header-row", status_code=202)
def post_header_row(access: UploadAccess, user: CurrentUser, choice: HeaderRowChoice) -> UploadStatus:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        choose_header_row(conn, client_id, upload_id, choice.round, user, choice.header_row)
        response = _upload_status(conn, upload_id)
    match_round_task.delay(str(upload_id), choice.round)  # after the commit, as for an upload
    return response


@app.get("/uploads/{upload_id}/findings")
def get_findings(access: UploadAccess) -> FindingsView:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        round_no = latest_round(conn, upload_id)
        stored = round_findings(conn, client_id, upload_id, round_no)
        if stored is None:
            raise RoundStateConflict(latest_status(conn, upload_id, round_no))
    return FindingsView(
        round=round_no, mapping_version=stored.mapping_version,
        groups=[
            FindingGroupView(
                check=g.check, field=g.field, severity=g.severity, direction=g.direction,
                amount=format(g.amount, "f") if g.amount else None,
                items=[_finding_item(f, stored.headers) for f in g.findings],
            )
            for g in groups(stored.findings)
        ],
    )


@app.get("/uploads/{upload_id}/review-copy")
def get_review_copy(access: UploadAccess) -> Response:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        data, name = copy_of_round(conn, client_id, upload_id)
    return Response(
        data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.get("/uploads/{upload_id}/corrections")
def get_corrections(access: UploadAccess) -> CorrectionsView:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        round_no = latest_round(conn, upload_id)
        stored = round_findings(conn, client_id, upload_id, round_no)
        if stored is None:
            raise RoundStateConflict(latest_status(conn, upload_id, round_no))
        corrections = round_corrections(
            conn, client_cipher(conn, client_id), upload_id, round_no, stored.mapping_id, stored.mapping_version
        )
    return CorrectionsView(
        round=round_no, mapping_version=stored.mapping_version,
        items=[_correction_item(c, round_no, stored.headers) for c in corrections],
    )


@app.get("/uploads/{upload_id}/mapping")
def get_mapping(access: UploadAccess) -> MappingView:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        round_no = latest_round(conn, upload_id)
        match = round_match(conn, upload_id, round_no)
        if match is None:
            raise RoundStateConflict(latest_status(conn, upload_id, round_no))
        cipher = client_cipher(conn, client_id)
        used = round_mapping(conn, cipher, upload_id, round_no)
        period = conn.execute("select period from app.uploads where upload_id = %s", (upload_id,)).fetchone()[0]
        history = monthly_history(approved_cycles(conn, cipher, client_id, period))
    return MappingView(
        round=round_no, tier=match.tier, header_row=match.header_row,
        columns=[
            MappingColumn(
                **asdict(proposal), profile=match.profiles.get(proposal.entry),
                stats=_stats_view(match.column_stats.get(proposal.entry)),
            ) for proposal in match.proposals
        ],
        missing=match.missing, targets={target: DESCRIPTIONS[target] for target in TARGETS},
        confirmed=used.columns if used else None,
        history={
            field: [MonthStatsView(period=f"{month:%Y-%m}", **_stats_view(stats).model_dump()) for month, stats in months]
            for field, months in history.items()
        },
    )


def _stats_view(stats: Stats | None) -> ValueStatsView | None:
    if stats is None:
        return None
    return ValueStatsView(
        count=stats.count, median=format(stats.median, "f"), min=format(stats.min, "f"), max=format(stats.max, "f")
    )


@app.post("/uploads/{upload_id}/mapping/confirm")
def post_mapping_confirm(access: UploadAccess, user: CurrentUser, decision: MappingDecision) -> MappingConfirmed:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        mapping_id, version = confirm_mapping(conn, client_id, upload_id, decision.round, user, decision.columns)
        status = latest_status(conn, upload_id, decision.round)
    check_round_task.delay(str(upload_id), decision.round)  # after the commit, as for an upload
    return MappingConfirmed(mapping_id=mapping_id, version=version, status=status)


@app.post("/uploads/{upload_id}/mapping/remap")
def post_mapping_remap(access: UploadAccess, user: CurrentUser, decision: MappingDecision) -> MappingConfirmed:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        mapping_id, version = remap_round(conn, client_id, upload_id, decision.round, user, decision.columns)
        status = latest_status(conn, upload_id, decision.round)
    check_round_task.delay(str(upload_id), decision.round)  # after the commit, as for a confirmation
    return MappingConfirmed(mapping_id=mapping_id, version=version, status=status)


@app.get("/uploads/{upload_id}/sign-off")
def get_sign_off(access: UploadAccess) -> SignOffView:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        screen = sign_off_screen(conn, client_id, upload_id)
    return SignOffView(
        round=screen.round, mapping_version=screen.mapping_version, can_sign_off=not screen.refusals,
        refusals=screen.refusals, open_warnings=[_finding_item(f, screen.headers) for f in screen.warnings],
        kept=[_correction_item(c, screen.round, screen.headers) for c in screen.kept],
        outside=[_correction_item(c, round_no, screen.headers) for round_no, c in screen.outside],
        leavers=screen.leavers,
    )


@app.post("/uploads/{upload_id}/sign-off", status_code=201)
def post_sign_off(access: UploadAccess, user: CurrentUser, decision: SignOffRequest) -> SignedOff:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        signed = sign_off(conn, client_id, upload_id, decision.round, decision.mapping_version, user)
    return SignedOff(**signed)


@app.get("/uploads/{upload_id}/change-set")
def get_change_set(access: UploadAccess) -> ChangeSetView:
    client_id, upload_id = access
    with client_transaction(client_id) as conn:
        stored = stored_change_set(conn, client_id, upload_id)
        if stored is None:
            raise RoundStateConflict(latest_status(conn, upload_id, latest_round(conn, upload_id)))
    return ChangeSetView(upload_id=upload_id, **stored)


def _finding_item(finding: Finding, headers: dict[str, str]) -> FindingItem:
    return FindingItem(
        id=finding.id, level=finding.level, row=finding.row, employee_id=finding.employee_id,
        message=message(finding, headers),
        suggestion=suggestion_text(finding.suggestion, headers) if finding.suggestion else None,
    )


def _correction_item(correction: Correction, round_no: int, headers: dict[str, str]) -> CorrectionItem:
    return CorrectionItem(
        id=correction.id, round=round_no, employee_id=correction.employee_id, field=correction.field,
        header=headers.get(correction.field), check=correction.check, outcome=correction.outcome,
        fix_kind=correction.fix_kind, original=correction.original, new=correction.new, reason=correction.reason,
    )


def _read_upload(file: UploadFile, sheet: str | None) -> tuple[bytes, str, str | None]:
    """The file rules shared by a new upload and a new round: size, format and sheet."""
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="the file is larger than 10 MB")
    file_format = Path(file.filename or "").suffix.lower().lstrip(".")
    if file_format not in ("xlsx", "csv"):
        raise HTTPException(status_code=415, detail="upload a .xlsx or .csv file")
    return data, file_format, _checked_sheet(data, sheet) if file_format == "xlsx" else None


def _checked_sheet(data: bytes, sheet: str | None) -> str | None:
    names = sheet_names(data)  # an unreadable workbook raises UnreadableFile: 422
    if sheet is None:
        if len(names) > 1:
            raise HTTPException(status_code=422, detail=f"choose a sheet: {', '.join(names)}")
        return None
    if sheet not in names:
        raise HTTPException(status_code=422, detail=f"no sheet named '{sheet}'")
    return sheet


def _severity_counts(findings: list[Finding]) -> dict[str, int]:
    counts = Counter(f.severity for f in findings)
    return {severity: counts[severity] for severity in SEVERITY_ORDER}


def _upload_status(conn: psycopg.Connection, upload_id: UUID) -> UploadStatus:
    client_id, period = conn.execute(
        "select client_id, period from app.uploads where upload_id = %s", (upload_id,)
    ).fetchone()
    round_no = latest_round(conn, upload_id)
    tier = conn.execute(
        "select tier from app.round_matches where upload_id = %s and round = %s", (upload_id, round_no)
    ).fetchone()
    stored = round_findings(conn, client_id, upload_id, round_no)
    return UploadStatus(
        upload_id=upload_id, client_id=client_id, period=f"{period:%Y-%m}", round=round_no,
        status=latest_status(conn, upload_id, round_no), tier=tier[0] if tier else None,
        findings=_severity_counts(stored.findings) if stored else None,
    )
