"""Validate real Compose interpolation without creating services or exposing secrets."""
import json
import subprocess
import tempfile
from pathlib import Path

from public_deploy import compose_command, compose_env, init_config, read_config, validate_compose

with tempfile.TemporaryDirectory(prefix="agenttrust-compose-") as folder:
    path = Path(folder) / ".env"
    init_config(path, "agenttrust.ci.dev", "directory.ci.dev")
    values = read_config(path)
    validate_compose(path, values)
    result = subprocess.run([*compose_command(path), "config", "--format", "json"],
                            env=compose_env(values), capture_output=True, text=True, check=True)
    services = json.loads(result.stdout)["services"]
    caddy = services["caddy"]
    assert caddy["build"]["args"] == {
        "SITE_ORIGIN": "https://agenttrust.ci.dev", "PEER_ORIGIN": "https://directory.ci.dev"}
    assert not any(v["type"] == "bind" for v in caddy.get("volumes", []))
    assert {p["target"] for p in caddy["ports"]} == {80, 443}
    assert all(not services[name].get("ports") for name in ("db", "api", "migrate"))
    assert services["api"]["environment"]["AGENTTRUST_ACTION_ORIGIN"] == "https://agenttrust.ci.dev"
    assert services["api"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert caddy["depends_on"]["api"]["condition"] == "service_healthy"
    assert services["db"]["restart"] == "unless-stopped"
    assert {v["target"] for v in services["db"]["volumes"]} == {"/var/lib/postgresql/data"}
    assert {v["target"] for v in caddy["volumes"]} == {"/data"}
print("Production Compose: PASS (real origins, isolated DB/API, persistent data, build and startup order)")
