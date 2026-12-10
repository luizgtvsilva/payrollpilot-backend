import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg


def owner_connect() -> psycopg.Connection:
    return psycopg.connect(os.environ["PP_OWNER_DSN"])


def app_connect() -> psycopg.Connection:
    return psycopg.connect(os.environ["PP_APP_DSN"])


# ponytail: one connection per block; add psycopg_pool when load needs it.
@contextmanager
def client_transaction(client_id: str) -> Iterator[psycopg.Connection]:
    """One transaction as pp_app, with the client set for row-level security.

    The block commits on exit and rolls back on an exception. A commit inside the block ends the client
    setting, so later queries in the block see no client rows.
    """
    with app_connect() as conn:
        conn.execute("select set_config('pp.client_id', %s, true)", (client_id,))
        yield conn
