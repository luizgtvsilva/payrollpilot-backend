import json
import os
from datetime import date

import pytest

TEST_DB = "localhost:5433/payrollpilot_test"
# Always overwrite: the tests must never run against the dev database.
os.environ["PP_OWNER_DSN"] = f"postgresql://pp_owner:{os.environ['PP_OWNER_PASSWORD']}@{TEST_DB}"
os.environ["PP_APP_DSN"] = f"postgresql://pp_app:{os.environ['PP_APP_PASSWORD']}@{TEST_DB}"
# The tests never call OpenRouter: the `model` fixture replaces the adapter, and without a key a leaked call fails
# before it leaves the machine.
os.environ["OPENROUTER_FAST_MODEL"] = "test/fast"
os.environ.pop("OPENROUTER_API_KEY", None)

from payrollpilot.openrouter import ModelReply  # noqa: E402
from payrollpilot.rebuild_db import rebuild_db  # noqa: E402  (needs the DSNs above)
from payrollpilot.worker import celery  # noqa: E402

celery.conf.task_always_eager = True  # the job runs inside the request, after the API's commit
celery.conf.task_eager_propagates = True


@pytest.fixture(scope="session", autouse=True)
def database():
    rebuild_db()


@pytest.fixture
def fresh_db():
    rebuild_db()


class FakeModel:
    """Stands in for OpenRouter. Answers `unknown` unless a test sets `answers` (header -> target)."""

    def __init__(self):
        self.answers: dict[str, str] = {}
        self.raw: str | None = None  # a fixed reply, for broken answers
        self.error: Exception | None = None
        self.during_call = None  # runs once inside the call, for jobs and users acting meanwhile
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    def __call__(self, model, messages, schema):
        self.calls.append((model, messages))
        if self.during_call:
            hook, self.during_call = self.during_call, None
            hook()
        if self.error:
            raise self.error
        if self.raw is not None:
            return ModelReply(f"{model}-fake", self.raw)
        columns = json.loads(messages[-1]["content"])["columns"]
        answers = [
            {"column": c["column"], "target": self.answers.get(c["header"], "unknown"), "reason": "fake"}
            for c in columns
        ]
        return ModelReply(f"{model}-fake", json.dumps({"answers": answers}))


@pytest.fixture(autouse=True)
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr("payrollpilot.gateway.complete_json", fake)
    return fake


@pytest.fixture
def checked_upload():
    """Uploads a file, matches it, confirms every open column (base_salary for unknowns) and runs the checks."""
    from payrollpilot.checking import check_round
    from payrollpilot.db import client_transaction
    from payrollpilot.uploads import confirm_mapping, create_upload, match_round, round_match

    def upload(client_id, data, file_format, period=date(2026, 12, 1)):
        with client_transaction(client_id) as conn:
            upload_id = create_upload(conn, client_id, period, "ana", file_format, None, data)
        match_round(upload_id, 1)
        with client_transaction(client_id) as conn:
            proposals = round_match(conn, upload_id, 1).proposals
            decisions = {p.entry: p.target or "base_salary" for p in proposals if p.needs_confirmation}
            if decisions:
                confirm_mapping(conn, client_id, upload_id, 1, "ana", decisions)
        check_round(upload_id, 1)
        return upload_id

    return upload
