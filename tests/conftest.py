import os

import pytest

TEST_DB = "localhost:5433/payrollpilot_test"
# Always overwrite: the tests must never run against the dev database.
os.environ["PP_OWNER_DSN"] = f"postgresql://pp_owner:{os.environ['PP_OWNER_PASSWORD']}@{TEST_DB}"
os.environ["PP_APP_DSN"] = f"postgresql://pp_app:{os.environ['PP_APP_PASSWORD']}@{TEST_DB}"

from payrollpilot.rebuild_db import rebuild_db  # noqa: E402  (needs the DSNs above)


@pytest.fixture(scope="session", autouse=True)
def database():
    rebuild_db()
