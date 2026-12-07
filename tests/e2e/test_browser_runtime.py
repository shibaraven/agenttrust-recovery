"""Browser E2E: the official runtime really runs both agents in Chrome, every write goes
through the runtime confirmation callback, and recovery works after reloads.

The LLM provider is replaced by a scripted OpenAI-compatible responder via request
interception (no real key, no real provider). Everything else is real: built site, real
FastAPI, real PostgreSQL, the peer site on a second origin, and the pinned runtime.

Requires: apps/agenttrust-web/dist built for http://127.0.0.1:8700 with the peer at
http://localhost:8701 (node scripts/build-agents.mjs && npm run build).
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

import psycopg
import pytest
from playwright.sync_api import Page, Route, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "packages/operation-core"), str(ROOT / "services/agenttrust-api")]
PG = os.environ.get("AGENTTRUST_TEST_PG", "postgresql://postgres@127.0.0.1:5433")
SITE = "http://127.0.0.1:8700"
PEER = "http://localhost:8701"
ROUTER = "https://api.otari.ai/api/v1"
FAKE_KEY = "sk-test-not-a-real-key-" + secrets.token_hex(4)


@pytest.fixture(scope="module")
def stack():
    from operation_core.db import migrate
    name = "at_e2e_" + secrets.token_hex(4)
    with psycopg.connect(f"{PG}/postgres", autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    migrate(f"{PG}/{name}")
    env = dict(os.environ,
               PYTHONPATH=os.pathsep.join([str(ROOT / "packages/operation-core"), str(ROOT / "services/agenttrust-api")]),
               AGENTTRUST_DSN=f"{PG.replace('postgres@', 'agenttrust_app@', 1)}/{name}",
               AGENTTRUST_SECURE_COOKIES="0", AGENTTRUST_FAULTS="1",
               AGENTTRUST_ACTION_ORIGIN=SITE, AGENTTRUST_STATIC_DIR=str(ROOT / "apps/agenttrust-web/dist"),
               PORT="8700")
    logs = Path(os.environ.get("AGENTTRUST_EVIDENCE_DIR", str(ROOT / "test-results")))
    logs.mkdir(parents=True, exist_ok=True)
    api = subprocess.Popen([sys.executable, "-m", "agenttrust_api"], env=env, cwd=ROOT,
                           stdout=open(logs / "e2e-api.log", "w"), stderr=subprocess.STDOUT)
    peer_log = logs / "e2e-peer.log"
    peer = subprocess.Popen(["node", str(ROOT / "third_party/agentify-website/scripts/serve_site.mjs"),
                             str(ROOT / "apps/agenttrust-peer/site"), "--port", "8701", "--open-as", "localhost",
                             "--log", str(peer_log)], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    import socket
    import urllib.request
    deadline = time.time() + 20
    while True:  # wait for both servers instead of a fixed sleep
        try:
            urllib.request.urlopen(f"{SITE}/health/ready", timeout=1)
            socket.create_connection(("127.0.0.1", 8701), timeout=1).close()
            break
        except OSError:
            if time.time() > deadline or api.poll() is not None or peer.poll() is not None:
                raise RuntimeError("E2E servers did not start (are ports 8700/8701 already in use?)")
            time.sleep(0.2)
    db = psycopg.connect(f"{PG}/{name}", autocommit=True)
    yield {"db": db, "peer_log": peer_log}
    db.close()
    api.terminate()
    peer.terminate()
    api.wait(5)
    with psycopg.connect(f"{PG}/postgres", autocommit=True) as c:
        c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (name,))
        c.execute(f'DROP DATABASE IF EXISTS "{name}"')


class ScriptedLLM:
    """OpenAI-compatible SSE responder. Each step decides the reply from the request."""

    def __init__(self):
        self.steps: list = []
        self.requests: list[dict] = []
        self.lock = threading.Lock()

    def load(self, steps):
        with self.lock:
            self.steps = list(steps)

    @staticmethod
    def last_tool_result(body: dict) -> dict:
        for m in reversed(body["messages"]):
            if m.get("role") == "tool":
                try:
                    return json.loads(m["content"])
                except (ValueError, TypeError):
                    return {"raw": m["content"]}
        return {}

    def handle(self, route: Route):
        url = route.request.url
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers={"access-control-allow-origin": "*", "access-control-allow-headers": "*",
                                               "access-control-allow-methods": "GET, POST, OPTIONS"})
            return
        if not url.endswith("/chat/completions"):
            # e.g. the settings panel's model list check
            route.fulfill(status=200, headers={"content-type": "application/json", "access-control-allow-origin": "*"},
                          body=json.dumps({"data": [{"id": "alibaba/qwen3.8-flash"}]}))
            return
        body = json.loads(route.request.post_data or "{}")
        auth = route.request.headers.get("authorization", "")
        with self.lock:
            self.requests.append({"auth": auth, "tools": [t["function"]["name"] for t in body.get("tools", [])],
                                  "system": (body["messages"][0].get("content") or "")[:120]})
            step = self.steps.pop(0) if self.steps else {"text": "(script finished)"}
        if callable(step):
            step = step(body)
        if "tool" in step:
            delta = {"tool_calls": [{"index": 0, "id": f"call_{secrets.token_hex(3)}", "type": "function",
                                     "function": {"name": step["tool"], "arguments": json.dumps(step.get("args", {}))}}]}
            finish = "tool_calls"
        else:
            delta = {"content": step["text"]}
            finish = "stop"
        chunks = [{"model": "scripted-e2e", "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                  {"model": "scripted-e2e", "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}]
        sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        route.fulfill(status=200, headers={"content-type": "text/event-stream", "access-control-allow-origin": "*"},
                      body=sse)


@pytest.fixture()
def browser_page(stack, request):
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("AGENTTRUST_BROWSER_PATH") or None,
                                    args=["--no-sandbox"])
        ctx = browser.new_context()
        ctx.tracing.start(screenshots=True, snapshots=True, sources=True)
        llm = ScriptedLLM()
        ctx.route(f"{ROUTER}/**", llm.handle)
        peer_requests: list[dict] = []
        ctx.on("request", lambda r: peer_requests.append({"url": r.url, "headers": r.headers})
               if r.url.startswith(PEER) else None)
        api_writes: list[str] = []
        ctx.on("request", lambda r: api_writes.append(r.url) if r.method == "POST" and "/v1/operations" in r.url else None)
        # BYOK setup for this tab only (the runtime reads it; the key goes only to the router).
        ctx.add_init_script(f"""
            sessionStorage.setItem("nsweb-byok-tab-key", {json.dumps(FAKE_KEY)});
            sessionStorage.setItem("nsweb-byok-router", {json.dumps(ROUTER)});
            sessionStorage.setItem("nsweb-byok-model", "alibaba/qwen3.8-flash");
        """)
        page = ctx.new_page()
        console: list[str] = []
        page.on("console", lambda m: console.append(f"{m.type}: {m.text}"))
        evidence = Path(os.environ.get("AGENTTRUST_EVIDENCE_DIR", str(ROOT / "test-results"))) / "browser"
        evidence.mkdir(parents=True, exist_ok=True)
        case = re.sub(r"[^a-zA-Z0-9_-]", "_", request.node.name)
        try:
            page.goto(SITE + "/")
            expect(page.locator("#assistant-status")).to_have_text(re.compile("Assistant connected"), timeout=20000)
            yield {"page": page, "llm": llm, "peer_requests": peer_requests, "api_writes": api_writes,
                   "console": console, "ctx": ctx}
        finally:
            try:
                active = next((p for p in reversed(ctx.pages) if not p.is_closed()), None)
                if active:
                    active.screenshot(path=str(evidence / f"{case}.png"), full_page=True)
                    status = active.locator("#assistant-status").all_text_contents()
                else:
                    status = []
                (evidence / f"{case}.json").write_text(json.dumps({
                    "browser": browser.version, "console": console, "assistant_status": status,
                    "business_write_urls": api_writes,
                    "llm_tools": [r["tools"] for r in llm.requests],
                }, indent=2), encoding="utf-8")
                ctx.tracing.stop(path=str(evidence / f"{case}.zip"))
            finally:
                browser.close()


def tenant_of(page: Page) -> str:
    return page.evaluate("fetch('/v1/session').then(r => r.json()).then(s => s.tenant_id)")


def confirm_dialog(page: Page, button: str, expect_text: list[str] | None = None):
    dialog = page.locator("dialog.assistant-review")
    expect(dialog).to_be_visible(timeout=15000)
    for t in expect_text or []:
        expect(dialog).to_contain_text(t)
    dialog.get_by_role("button", name=button).click()
    expect(dialog).to_have_count(0)


def chat(page: Page, text: str):
    page.locator("#ns-input").fill(text)
    page.locator("#ns-send").click()


def test_E1_A18_agents_run_in_browser_and_order_goes_through_runtime_confirmation(browser_page, stack):
    page, llm = browser_page["page"], browser_page["llm"]
    llm.load([
        {"tool": "website_order_preview", "args": {"item_id": "FILTER-01", "quantity": 2}},
        {"tool": "website_operation_propose", "args": {"item_id": "FILTER-01", "quantity": 2}},
        lambda body: {"tool": "website_operation_approve_commit", "args": {
            "operation_id": ScriptedLLM.last_tool_result(body)["result"]["operation_id"],
            "proposal_revision": 1,
            "action_digest": ScriptedLLM.last_tool_result(body)["result"]["action_digest"]}},
        lambda body: {"text": f"Order state: {ScriptedLLM.last_tool_result(body)['result']['state']}"},
    ])
    chat(page, "Order 2 FILTER-01 cartridges")
    confirm_dialog(page, "Save the proposal", ["Save this order proposal?", "¥3,000", "Saves a proposal only"])
    confirm_dialog(page, "Approve and submit", ["Approve and submit this demo order?", "FILTER-01", "¥3,000",
                                                "create_demo_order"])
    expect(page.locator("#ns-msgs")).to_contain_text("Order state: COMMITTED", timeout=15000)
    db = stack["db"]
    tenant = tenant_of(page)
    assert db.execute("SELECT count(*) FROM mock_orders WHERE tenant_id = %s", (tenant,)).fetchone()[0] == 1
    # approve and commit are two phases of ONE runtime invocation (same request ID).
    rows = db.execute("""SELECT event, runtime_request_id FROM audit_events WHERE tenant_id = %s
                         AND event IN ('approved','committed') ORDER BY event_id""", (tenant,)).fetchall()
    assert [r[0] for r in rows] == ["approved", "committed"] and rows[0][1] == rows[1][1] and rows[0][1]
    # The model only ever saw website_* tools from the registry, and the key went only to the router.
    assert all(r["auth"] == f"Bearer {FAKE_KEY}" for r in llm.requests)
    assert "website_operation_approve_commit" in llm.requests[0]["tools"]
    assert all("authorization" not in r["headers"] for r in browser_page["peer_requests"])


def test_E2_A18_declined_confirmation_never_reaches_executor(browser_page, stack):
    page, llm = browser_page["page"], browser_page["llm"]
    llm.load([
        {"tool": "website_operation_propose", "args": {"item_id": "GLOVE-02", "quantity": 3}},
        lambda body: {"text": f"Receipt status: {ScriptedLLM.last_tool_result(body).get('status')}"},
    ])
    tenant = tenant_of(page)
    chat(page, "Propose 3 boxes of gloves")
    confirm_dialog(page, "Don't save")
    expect(page.locator("#ns-msgs")).to_contain_text("Receipt status: cancelled", timeout=15000)
    db = stack["db"]
    assert db.execute("SELECT count(*) FROM operation_keys WHERE tenant_id = %s", (tenant,)).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM runtime_invocations WHERE tenant_id = %s", (tenant,)).fetchone()[0] == 0
    assert not [u for u in browser_page["api_writes"]], "no write request may leave the browser"


def test_E3_A17_A18_peer_consent_unknown_tools_and_key_isolation(browser_page, stack):
    page, llm = browser_page["page"], browser_page["llm"]
    # 1) A tool the network does not offer cannot run (fail closed, nothing written).
    llm.load([
        {"tool": "website_operation_commit", "args": {"operation_id": "x"}},
        lambda body: {"text": "TOOL-RESULT: " + json.dumps(ScriptedLLM.last_tool_result(body))[:200]},
    ])
    chat(page, "Commit something without approval")
    expect(page.locator("#ns-msgs")).to_contain_text("TOOL-RESULT", timeout=15000)
    assert not browser_page["api_writes"]
    # 2) Declined consent: nothing is sent to the peer origin.
    before = len(browser_page["peer_requests"])
    llm.load([
        {"tool": "consumables_directory", "args": {"request": "FILTER-01 replacement interval"}},
        {"text": "Partner declined."},
    ])
    chat(page, "What is the replacement interval for FILTER-01?")
    card = page.locator("#ns-msgs .ns-consent").last
    expect(card).to_be_visible(timeout=15000)
    expect(card).to_contain_text("localhost:8701")
    card.get_by_role("button", name=re.compile("Decline|Don't|No", re.I)).first.click()
    expect(page.locator("#ns-msgs")).to_contain_text("Partner declined.", timeout=15000)
    assert len(browser_page["peer_requests"]) == before
    # 3) Allowed: the peer's network loads from the second origin and runs in THIS browser,
    #    reading through its bridge; our key never reaches the peer.
    llm.load([
        {"tool": "consumables_directory", "args": {"request": "FILTER-01 replacement interval"}},
        {"tool": "website_get_reference", "args": {"item_id": "FILTER-01"}},
        lambda body: {"text": "Directory: " + ScriptedLLM.last_tool_result(body).get("result", {}).get("replacement_interval", "?")},
        lambda body: {"text": "Front relays: " + str(body["messages"][-1].get("content"))[:160]},
    ])
    chat(page, "What is the replacement interval for FILTER-01?")
    card = page.locator("#ns-msgs .ns-consent").last
    expect(card).to_be_visible(timeout=15000)
    card.get_by_role("button", name=re.compile("^Allow", re.I)).first.click()
    expect(page.locator("#ns-msgs")).to_contain_text("Front relays", timeout=30000)
    expect(page.locator("#ns-msgs")).to_contain_text("Every 6 months", timeout=5000)
    peer_urls = [r["url"] for r in browser_page["peer_requests"]]
    assert any(u.endswith("/agent-manifest.json") for u in peer_urls)
    assert any("consumables_directory.network.json" in u for u in peer_urls)
    assert all("authorization" not in r["headers"] and FAKE_KEY not in r["url"] for r in browser_page["peer_requests"])
    assert any("Consumables Directory" in r["system"] or "directory" in r["system"].lower() for r in llm.requests)
    assert not browser_page["api_writes"]


def _save_proposal_via_ui(page: Page, item_label: str = "FILTER-01") -> str:
    page.get_by_role("button", name="Save proposal").click()
    confirm_dialog(page, "Save the proposal")
    op = page.locator(".detail-head code")
    expect(op).to_have_text(re.compile(r"^[0-9a-f-]{36}$"), timeout=10000)
    return op.inner_text()


def test_E4_A02_A23_lost_commit_response_then_reload_finds_same_receipt(browser_page, stack):
    page = browser_page["page"]
    op = _save_proposal_via_ui(page)
    page.get_by_role("button", name="Lose the next commit response").click()
    expect(page.locator(".notice")).to_contain_text("the next submit response will be lost")
    page.get_by_role("button", name="Approve & submit").click()
    confirm_dialog(page, "Approve and submit", ["¥3,000"])
    # The DB committed, the response was dropped: the UI must say UNKNOWN, not failure.
    expect(page.locator(".banner-unknown")).to_contain_text("may have completed", timeout=25000)
    commits = [u for u in browser_page["api_writes"] if u.endswith("/commit")]
    assert len(commits) == 1, "an unknown commit is never resent automatically"
    page.reload()
    expect(page.locator("#assistant-status")).to_have_text(re.compile("Assistant connected"), timeout=20000)
    page.get_by_text("Decided").click()
    page.locator(".op", has_text=re.compile("FILTER-01")).first.click()
    expect(page.locator(".receipt")).to_contain_text("Order DEMO-", timeout=10000)
    db = stack["db"]
    assert db.execute("SELECT count(*) FROM mock_orders WHERE operation_id = %s", (op,)).fetchone()[0] == 1
    assert len([u for u in browser_page["api_writes"] if u.endswith("/commit")]) == 1


def test_E5_storyboard_interrupted_before_commit_void_then_late_commit_blocked(browser_page, stack):
    page = browser_page["page"]
    op = _save_proposal_via_ui(page)
    page.get_by_role("button", name="Pause the next submission").click()
    expect(page.locator(".notice")).to_contain_text("the next submission will pause")
    page.get_by_role("button", name="Approve & submit").click()
    confirm_dialog(page, "Approve and submit")
    time.sleep(1.0)
    page.reload()  # the tab goes away while the commit is held server-side
    expect(page.locator("#assistant-status")).to_have_text(re.compile("Assistant connected"), timeout=20000)
    page.locator(".op", has_text=op[:8]).first.click()
    expect(page.locator(".detail-head")).to_contain_text("Pending", timeout=10000)
    page.get_by_role("button", name="Terminate").click()
    confirm_dialog(page, "Terminate the operation", ["If the operation already completed"])
    expect(page.locator(".receipt")).to_contain_text("No order · USER_CANCEL", timeout=10000)
    page.get_by_role("button", name="Release held commit").click()
    expect(page.locator(".timeline")).to_contain_text("Late commit blocked", timeout=15000)
    db = stack["db"]
    assert db.execute("SELECT count(*) FROM mock_orders WHERE operation_id = %s", (op,)).fetchone()[0] == 0
    assert db.execute("SELECT state FROM operations WHERE operation_id = %s", (op,)).fetchone()[0] == "TERMINAL_REJECTED"


def test_E6_A19_mismatched_review_never_reaches_executor(browser_page, stack):
    page = browser_page["page"]
    op = _save_proposal_via_ui(page)
    writes_before = len(browser_page["api_writes"])
    result = page.evaluate("""async (op) => {
        try {
            await globalThis.AgentTrustMount.runAction("operation_approve_commit",
                {operation_id: op, proposal_revision: 1, action_digest: "0".repeat(64)});
            return "ran";
        } catch (e) { return String(e.message); }
    }""", op)
    assert result.startswith("Nothing ran"), result
    assert len(browser_page["api_writes"]) == writes_before
    assert stack["db"].execute("SELECT count(*) FROM approvals WHERE operation_id = %s", (op,)).fetchone()[0] == 0
