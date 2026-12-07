"""Deployment boundaries: no real accounts, DNS writes or production credentials."""
import json
import os
import socket
import ssl
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import public_deploy as deploy

SITE, PEER = "agenttrust.demo.dev", "directory.demo.dev"


@pytest.mark.parametrize("host", [
    "https://demo.dev", "demo.dev:443", "demo.dev/path", "localhost", "127.0.0.1",
    "site.internal", "site.example.com", "demo..dev", "-demo.dev", "demo.dev\nEXTRA=1",
])
def test_reject_non_public_or_unsafe_host(host):
    with pytest.raises(ValueError):
        deploy.hosts(host, PEER)


def test_distinct_origins_and_case_normalization():
    assert deploy.hosts(SITE.upper(), PEER) == (SITE, PEER)
    with pytest.raises(ValueError):
        deploy.hosts(SITE, SITE.upper())


def test_secret_creation_is_private_independent_and_never_overwritten(tmp_path, capsys):
    path = tmp_path / ".env"
    assert deploy.main(["init", "--site", SITE, "--peer", PEER, "--env-file", str(path)]) == 0
    values = deploy.read_config(path)
    before = path.read_bytes()
    assert len({values[key] for key in deploy.KEYS[2:]}) == 3
    stdout = capsys.readouterr().out
    assert all(values[key] not in stdout for key in deploy.KEYS[2:])
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0
    assert deploy.main(["init", "--site", SITE, "--peer", PEER, "--env-file", str(path)]) == 1
    assert path.read_bytes() == before


@pytest.mark.parametrize("name", ["credentials.txt", ".env.example"])
def test_secrets_cannot_be_written_to_publishable_file(tmp_path, name):
    with pytest.raises(ValueError):
        deploy.init_config(tmp_path / name, SITE, PEER)
    assert not (tmp_path / name).exists()


@pytest.mark.parametrize("mutation", ["weak", "reused", "duplicate", "extra", "missing"])
def test_reject_invalid_configuration(tmp_path, mutation):
    path = tmp_path / ".env"
    deploy.init_config(path, SITE, PEER)
    values = deploy.read_config(path)
    if mutation == "weak":
        values["PG_APP_PASSWORD"] = "change-me"
    if mutation == "reused":
        values["CURSOR_SECRET"] = values["PG_APP_PASSWORD"]
    if mutation == "missing":
        del values["SITE_HOST"]
    data = "".join(f"{k}={v}\n" for k, v in values.items())
    data += {"duplicate": f"SITE_HOST={SITE}\n", "extra": "EXTRA=value\n"}.get(mutation, "")
    path.write_text(data, encoding="utf-8")
    with pytest.raises(ValueError):
        deploy.read_config(path)


def test_validated_file_overrides_shell_values(monkeypatch):
    monkeypatch.setenv("SITE_HOST", "wrong.demo.dev")
    monkeypatch.setenv("PG_APP_PASSWORD", "unrelated")
    values = {"SITE_HOST": SITE, "PG_APP_PASSWORD": "validated"}
    assert all(deploy.compose_env(values)[key] == value for key, value in values.items())


@pytest.mark.parametrize("addresses,expected", [
    (["127.0.0.1"], []),
    (["10.0.0.2"], []),
    (["8.8.8.8", "::1"], []),
    (["8.8.8.8", "1.1.1.1"], ["8.8.8.8"]),
])
def test_dns_rejects_private_or_wrong_server_addresses(monkeypatch, addresses, expected):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in addresses])
    with pytest.raises(ValueError):
        deploy.check_dns(SITE, PEER, expected)


def test_dns_accepts_all_expected_public_addresses(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))])
    assert deploy.check_dns(SITE, PEER, ["8.8.8.8"]) == {SITE: ["8.8.8.8"], PEER: ["8.8.8.8"]}


def test_tls_failures_never_become_public_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(deploy, "check_dns", lambda *a: {})
    def untrusted(*a, **kw):
        raise ssl.SSLCertVerificationError("untrusted certificate")
    monkeypatch.setattr(deploy, "request", untrusted)
    path = tmp_path / "evidence.json"
    result = deploy.verify_public(SITE, PEER, path)
    assert result["status"] == "INCOMPLETE"
    assert result["browser_recovery"] == result["live_llm"] == "NOT_RUN"
    assert all(c["status"] == "FAIL" for c in result["checks"][1:])
    assert json.loads(path.read_text("utf-8")) == result


def test_partial_dns_and_wrong_peer_are_reported(tmp_path, monkeypatch):
    def wrong_dns(*a):
        raise ValueError("wrong DNS")
    monkeypatch.setattr(deploy, "check_dns", wrong_dns)
    def reply(host, path, **kw):
        if kw.get("https") is False:
            return 308, {"location": f"https://{host}/"}, b""
        headers = {"x-content-type-options": "nosniff", "strict-transport-security": "max-age=31536000",
                   "content-security-policy": f"script-src 'self'; frame-src https://{PEER}",
                   "cache-control": "no-store"}
        if path == "/health/ready":
            return 200, headers, b'{"db":"primary","bundle_compatible":true}'
        if path == "/v1/operations":
            return 401, headers, b""
        if path.endswith(".json"):
            return 200, {**headers, "access-control-allow-origin": "*"}, b'{"allowed_peers":["https://wrong.demo.dev"]}'
        return 200, headers, b"<html>fixture</html>"
    monkeypatch.setattr(deploy, "request", reply)
    result = deploy.verify_public(SITE, PEER, tmp_path / "result.json")
    failed = [c["check"] for c in result["checks"] if c["status"] == "FAIL"]
    assert failed == ["public_dns", f"public_json:{SITE}/agents/agent-manifest.json"]
    assert result["status"] == "INCOMPLETE"
