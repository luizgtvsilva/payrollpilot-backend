import logging
from pathlib import Path

from payrollpilot.db import owner_connect
from payrollpilot.seed import seed


def rebuild_db() -> None:
    """Recreates the schema from schema.sql, then seeds the synthetic data."""
    # One execute() for the whole script: allowed because it has no parameters.
    with owner_connect() as conn:
        conn.execute(Path(__file__).with_name("schema.sql").read_text())
    seed()


if __name__ == "__main__":
    # INFO, so every key unwrap shows in the container log (design 5.6). The one-shot rebuild keeps console logs only
    # and sends no telemetry.
    logging.basicConfig(level=logging.INFO)
    rebuild_db()
