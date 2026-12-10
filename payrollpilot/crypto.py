import json
import logging
import os
from typing import Any

import psycopg
from cryptography.fernet import Fernet

logger = logging.getLogger(__name__)


def _master() -> Fernet:
    # The master key stands in for the regional key service (design 5.6).
    return Fernet(os.environ["PP_MASTER_KEY"])


def new_wrapped_data_key() -> bytes:
    """A new data key for one client, encrypted with the master key."""
    return _master().encrypt(Fernet.generate_key())


def client_cipher(conn: psycopg.Connection, client_id: str) -> Fernet:
    """The client's unwrapped data key.

    Reads through `conn`, so row-level security hides the keys of other clients: LookupError then.
    """
    row = conn.execute("select wrapped_key from app.client_keys where client_id = %s", (client_id,)).fetchone()
    if row is None:
        raise LookupError(client_id)
    cipher = Fernet(_master().decrypt(row[0]))
    logger.info("unwrapped data key client_id=%s", client_id)
    return cipher


def seal_json(cipher: Fernet, value: object) -> bytes:
    """A value as JSON, encrypted with the client's key: how every personal payload is stored."""
    return cipher.encrypt(json.dumps(value).encode())


def open_json(cipher: Fernet, token: bytes) -> Any:
    return json.loads(cipher.decrypt(token))
