import json
import subprocess
from pathlib import Path

REPO = Path(__file__).parents[1]
# The only service that may hold the owner credential: it rebuilds the schema, then exits.
OWNER_SERVICES = {"rebuild"}


def test_long_running_services_get_no_owner_credential():
    # The table owner bypasses row-level security and the revoked rights (design 9.4).
    config = json.loads(
        subprocess.run(
            ["docker", "compose", "config", "--format", "json"], cwd=REPO, check=True, capture_output=True, text=True
        ).stdout
    )
    holders = [
        name for name, service in config["services"].items()
        if "PP_OWNER_DSN" in (service.get("environment") or {})
    ]
    assert sorted(holders) == sorted(OWNER_SERVICES)


def test_only_the_worker_holds_the_model_key():
    config = json.loads(
        subprocess.run(
            ["docker", "compose", "config", "--format", "json"], cwd=REPO, check=True, capture_output=True, text=True
        ).stdout
    )
    holders = [
        name for name, service in config["services"].items()
        if "OPENROUTER_API_KEY" in (service.get("environment") or {})
    ]
    assert holders == ["worker"]
