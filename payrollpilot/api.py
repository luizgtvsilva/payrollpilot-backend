import logging
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from psycopg.rows import class_row
from pydantic import BaseModel

from payrollpilot.db import app_connect

# INFO, so every key unwrap shows in the container log (design 5.6). Uvicorn configures only its own loggers.
# Plan 6 replaces this with OpenTelemetry.
logging.basicConfig(level=logging.INFO)

app = FastAPI(title="PayrollPilot")


class Client(BaseModel):
    id: str
    name: str
    country: str


# POC identity: a trusted header names a seeded user. Production takes the user from TMF's single sign-on.
def current_user(x_user_id: Annotated[str | None, Header()] = None) -> str:
    if x_user_id is not None:
        with app_connect() as conn:
            if conn.execute("select 1 from app.users where id = %s", (x_user_id,)).fetchone():
                return x_user_id
    raise HTTPException(status_code=401, detail="Unknown user")


def require_client_access(client_id: str, user: Annotated[str, Depends(current_user)]) -> str:
    # An unknown client also gets 403, so the API does not reveal which clients exist.
    with app_connect() as conn:
        allowed = conn.execute(
            "select 1 from app.user_clients where user_id = %s and client_id = %s", (user, client_id)
        ).fetchone()
    if not allowed:
        raise HTTPException(status_code=403, detail="No access to this client")
    return client_id


@app.get("/clients")
def list_clients(user: Annotated[str, Depends(current_user)]) -> list[Client]:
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
