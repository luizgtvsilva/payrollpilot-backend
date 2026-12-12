"""Celery app. Messages carry IDs only; the job reads everything else from Postgres (design 5.5)."""

import os
from uuid import UUID

from celery import Celery

from payrollpilot.checking import check_round
from payrollpilot.uploads import match_round

# The broker URL is unset in tests, where tasks run eagerly inside the request.
celery = Celery("payrollpilot", broker=os.environ.get("PP_BROKER_URL"))
celery.conf.update(
    task_acks_late=True,  # a crashed worker's task runs again; every task is safe to repeat
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
)


@celery.task(name="match_round")
def match_round_task(upload_id: str, round_no: int) -> None:
    match_round(UUID(upload_id), round_no)
    # An exact match leaves the round in `checking`; any other round is a no-op here (check_round tests the status).
    check_round(UUID(upload_id), round_no)


@celery.task(name="check_round")
def check_round_task(upload_id: str, round_no: int) -> None:
    check_round(UUID(upload_id), round_no)
