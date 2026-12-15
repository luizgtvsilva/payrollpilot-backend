import json
import subprocess
from pathlib import Path

REPO = Path(__file__).parents[1]
# The only service that may hold the owner credential: it rebuilds the schema, then exits.
OWNER_SERVICES = {"rebuild"}


def compose_config():
    return json.loads(subprocess.run(
        ["docker", "compose", "config", "--format", "json"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout)


def test_long_running_services_get_no_owner_credential():
    # The table owner bypasses row-level security and the revoked rights (design 9.4).
    holders = [
        name for name, service in compose_config()["services"].items()
        if "PP_OWNER_DSN" in (service.get("environment") or {})
    ]
    assert sorted(holders) == sorted(OWNER_SERVICES)


def test_only_the_worker_holds_the_model_key():
    holders = [
        name for name, service in compose_config()["services"].items()
        if "OPENROUTER_API_KEY" in (service.get("environment") or {})
    ]
    assert holders == ["worker"]


def test_api_and_worker_send_telemetry_to_lgtm():
    services = compose_config()["services"]
    assert services["lgtm"]["image"] == "grafana/otel-lgtm:0.35.0"
    for name in ("api", "worker"):
        assert services[name]["environment"]["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://lgtm:4318"
        assert services[name]["environment"]["OTEL_METRIC_EXPORT_INTERVAL"] == "5000"


def test_the_telemetry_service_holds_no_secret_and_no_volume():
    lgtm = compose_config()["services"]["lgtm"]
    assert not [k for k in (lgtm.get("environment") or {}) if any(s in k for s in ("PP_", "OPENROUTER", "PASSWORD"))]
    assert all(v["type"] == "bind" and v.get("read_only") for v in lgtm.get("volumes", []))
    # The image gives anonymous users the Admin role: the loopback binding keeps Grafana off the LAN.
    assert [(p["host_ip"], p["target"]) for p in lgtm["ports"]] == [("127.0.0.1", 3000)]
