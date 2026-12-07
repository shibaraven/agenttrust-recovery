"""Real TLS + production Caddy configuration. Only provider replies are scripted."""
import http.client
import json
import os
import re
import socket
import ssl
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/e2e"))
from test_browser_runtime import ScriptedLLM, ROUTER, FAKE_KEY, chat, confirm_dialog

SITE = "https://agenttrust.localhost:8443"
PEER = "https://directory.localhost:8443"
OUT = Path(os.environ.get("AGENTTRUST_EVIDENCE_DIR", ROOT / "test-results/https"))
ADDRESS = os.environ.get("AGENTTRUST_HTTPS_ADDRESS", "127.0.0.1")


def tls_get(host, path, *, trust=True, headers=None):
    context = ssl.create_default_context(cafile=os.environ["AGENTTRUST_HTTPS_CA"]) if trust else ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with socket.create_connection((ADDRESS, 8443), timeout=10) as raw:
        with context.wrap_socket(raw, server_hostname=host) as connection:
            extra = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
            connection.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}:8443\r\n{extra}Connection: close\r\n\r\n".encode())
            response = http.client.HTTPResponse(connection)
            response.begin()
            return response.status, dict(response.getheaders()), response.read()


def test_tls_chain_hostname_readiness_headers_and_public_artifacts():
    # Negative control: a fresh trust context must reject our private CA.
    with pytest.raises(ssl.SSLCertVerificationError):
        tls_get("agenttrust.localhost", "/", trust=False)
    # Caddy may reject unknown SNI before presenting a certificate.
    with pytest.raises(ssl.SSLError):
        tls_get("wrong.localhost", "/")
    status, headers, body = tls_get("agenttrust.localhost", "/health/ready")
    assert status == 200
    ready = json.loads(body)
    assert ready["db"] == "primary" and ready["bundle_compatible"]
    assert headers["Cache-Control"] == "no-store"
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    assert "https://directory.localhost:8443" in headers["Content-Security-Policy"]
    assert headers["Strict-Transport-Security"] == "max-age=31536000"
    for host, path in [
        ("agenttrust.localhost", "/agents/agent-manifest.json"),
        ("directory.localhost", "/agent-manifest.json"),
        ("directory.localhost", "/consumables_directory.network.json"),
    ]:
        status, public, body = tls_get(host, path, headers={"Origin": SITE})
        assert status == 200 and public["Access-Control-Allow-Origin"] == "*"
        json.loads(body)
    status, private, body = tls_get("agenttrust.localhost", "/v1/operations", headers={"Origin": PEER})
    assert status == 401 and "Access-Control-Allow-Origin" not in private
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "https-readiness.json").write_text(json.dumps({
        "tls_chain_verified": True, "untrusted_ca_rejected": True, "wrong_hostname_rejected": True,
        "ready": ready, "headers": headers, "business_cors": "absent",
    }, indent=2), encoding="utf-8")


@pytest.fixture
def browser():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        address = socket.gethostbyname(ADDRESS)
        browser = p.chromium.launch(args=["--no-sandbox",
            f"--host-resolver-rules=MAP agenttrust.localhost {address}, MAP directory.localhost {address}"])
        # No ignore_https_errors: Chromium must trust the imported test root.
        context = browser.new_context()
        context.tracing.start(screenshots=True, snapshots=True, sources=True)
        llm = ScriptedLLM()
        context.route(f"{ROUTER}/**", llm.handle)
        context.add_init_script(f"""
            sessionStorage.setItem("nsweb-byok-tab-key", {json.dumps(FAKE_KEY)});
            sessionStorage.setItem("nsweb-byok-router", {json.dumps(ROUTER)});
            sessionStorage.setItem("nsweb-byok-model", "alibaba/qwen3.8-flash");
            window.__csp = [];
            window.addEventListener('securitypolicyviolation', e => window.__csp.push(e.violatedDirective));
        """)
        page = context.new_page()
        peers = []
        context.on("request", lambda r: peers.append({"url": r.url, "headers": r.headers}) if r.url.startswith(PEER) else None)
        try:
            page.goto(SITE)
            expect(page.locator("#assistant-status")).to_contain_text("Assistant connected", timeout=20000)
            yield page, context, llm, peers
        finally:
            page.screenshot(path=str(OUT / "https-browser.png"), full_page=True)
            context.tracing.stop(path=str(OUT / "https-browser.zip"))
            browser.close()


def test_https_browser_secure_session_recovery_and_peer_bridge(browser):
    page, context, llm, peers = browser
    assert page.evaluate("isSecureContext") is True
    cookies = {c["name"]: c for c in context.cookies()}
    for name in ("at_session", "at_recovery"):
        assert cookies[name]["secure"] and cookies[name]["httpOnly"]
        assert cookies[name]["sameSite"] == "Strict"
        assert cookies[name]["domain"] == "agenttrust.localhost"
    assert page.evaluate("fetch('/v1/operations', {method:'POST',headers:{'content-type':'application/json'},body:'{}'}).then(r=>r.status)") == 403
    page.get_by_role("button", name="Save proposal", exact=True).click()
    confirm_dialog(page, "Save the proposal")
    expect(page.locator(".detail-head code")).to_have_text(re.compile(r"^[a-f0-9-]{36}$"))
    op = page.locator(".detail-head code").inner_text()
    page.get_by_role("button", name="Lose the next commit response").click()
    page.get_by_role("button", name="Approve & submit").click()
    confirm_dialog(page, "Approve and submit")
    expect(page.locator(".banner-unknown")).to_contain_text("may have completed", timeout=25000)
    page.reload()
    page.get_by_text("Decided", exact=False).first.click()
    page.locator(".op", has_text="FILTER-01").first.click()
    expect(page.locator(".detail-head code")).to_have_text(op)
    expect(page.locator(".receipt")).to_contain_text("Order DEMO-")
    llm.load([
        {"tool": "consumables_directory", "args": {"request": "FILTER-01 replacement interval"}},
        {"tool": "website_get_reference", "args": {"item_id": "FILTER-01"}},
        lambda b: {"text": "Directory: " + ScriptedLLM.last_tool_result(b).get("result", {}).get("replacement_interval", "?")},
        lambda b: {"text": "HTTPS partner result: " + str(b["messages"][-1].get("content"))[:180]},
    ])
    chat(page, "What is the FILTER-01 replacement interval?")
    card = page.locator("#ns-msgs .ns-consent").last
    expect(card).to_be_visible(timeout=15000)
    card.get_by_role("button", name=re.compile("^Allow", re.I)).first.click()
    expect(page.locator("#ns-msgs")).to_contain_text("Every 6 months", timeout=30000)
    assert any("/bridge/" in r["url"] for r in peers)
    assert all("authorization" not in r["headers"] and "cookie" not in r["headers"] for r in peers)
    assert not page.evaluate("window.__csp")
    (OUT / "https-browser.json").write_text(json.dumps({
        "secure_context": True, "browser_tls_verification": True, "provider": "SCRIPTED",
        "secure_httponly_strict_cookies": True, "csrf_rejected": True,
        "recovered_operation": op, "peer_requests": [r["url"] for r in peers],
        "peer_received_credentials": False, "csp_violations": [],
    }, indent=2), encoding="utf-8")
