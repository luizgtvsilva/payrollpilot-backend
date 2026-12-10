import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet, InvalidToken

from payrollpilot.crypto import client_cipher
from payrollpilot.db import client_transaction

REPO = Path(__file__).parents[1]


def test_failed_unwrap_logs_nothing(caplog, monkeypatch):
    monkeypatch.setenv("PP_MASTER_KEY", Fernet.generate_key().decode())
    caplog.set_level(logging.INFO, logger="payrollpilot.crypto")
    with client_transaction("co-andes") as conn, pytest.raises(InvalidToken):
        client_cipher(conn, "co-andes")
    assert caplog.records == []


def test_rebuild_command_shows_key_unwraps():
    # A fresh process, as in the container: pytest's own log capture is not in the way.
    result = subprocess.run(
        [sys.executable, "-m", "payrollpilot.rebuild_db"], cwd=REPO, env=os.environ, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "unwrapped data key client_id=co-andes" in result.stderr


def test_api_process_shows_info_logs():
    result = subprocess.run(
        [sys.executable, "-c", "import logging, payrollpilot.api;"
         " print(logging.getLogger('payrollpilot.crypto').isEnabledFor(logging.INFO))"],
        cwd=REPO, env=os.environ, capture_output=True, text=True,
    )
    assert result.stdout.strip() == "True", result.stderr
